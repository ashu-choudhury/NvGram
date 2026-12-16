"""Real wxGTK windows with simulated media and Telegram actions."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import CallStateChanged, SpeechAnnounceRequested
from nvgram.media.call_service import CallSession, GroupCallSession
from nvgram.ui.call_dialog import CallDialog
from nvgram.ui.group_call_dialog import GroupCallDialog


@pytest.fixture
def windows():
    app = wx.App.Get() or wx.App(False)
    bus = EventBus()
    bus.publish_soon = Mock()
    calls = Mock()
    calls.list_audio_devices.return_value = ([], [])
    calls.calls = {1: CallSession(1, 42, False, False)}
    calls.group_calls = {2: GroupCallSession(2, 10)}
    client = SimpleNamespace(users={42: {"first_name": "Alex"}}, chats={})
    dialogs = []

    def create(group=False):
        if group:
            dlg = GroupCallDialog(None, 10, 2, bus, calls, client, Mock())
        else:
            dlg = CallDialog(None, bus, calls, client, Mock(), call_id=1)
        dialogs.append(dlg)
        dlg.Show()
        return dlg

    yield create, calls, bus
    for dlg in dialogs:
        if dlg and not dlg.IsBeingDeleted():
            dlg.Destroy()
    app.Yield()


def test_private_shortcuts_and_close(windows):
    create, calls, bus = windows
    dialog = create()

    def press(letter):
        event = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
        event.SetControlDown(True)
        event.SetKeyCode(ord(letter))
        dialog._on_key(event)

    press("M")
    calls.set_muted.assert_not_called()
    press("A")
    calls.accept_call.assert_called_once_with(1)
    session = calls.calls[1]
    session.state = "callStateReady"
    session.webrtc_state = "CONNECTED"
    session.connected_at = time.monotonic() - 65
    dialog._refresh()
    dialog._tick(None)
    press("M")
    calls.set_muted.assert_called_once_with(1, True)
    press("D")
    announcement = bus.publish_soon.call_args.args[0]
    assert isinstance(announcement, SpeechAnnounceRequested)
    assert "01:05" in announcement.text and "Alex" in announcement.text
    press("E")
    calls.hang_up.assert_called_once_with(1)


def test_remote_close_does_not_discard_again(windows):
    create, calls, _ = windows
    dialog = create()
    dialog._on_call_state(CallStateChanged(1, 42, "callStateDiscarded", False, False))
    calls.hang_up.assert_not_called()


def test_group_close_leaves_without_ending(windows, monkeypatch):
    create, calls, _ = windows
    dialog = create(group=True)
    monkeypatch.setattr(wx, "MessageBox", lambda *args: wx.NO)
    dialog._on_end(None)
    calls.end_group_call.assert_not_called()
    calls.leave_group_call.assert_not_called()
    dialog.Close()
    calls.leave_group_call.assert_called_once_with(2)


def test_confirmed_end_does_not_also_leave(windows, monkeypatch):
    create, calls, _ = windows
    dialog = create(group=True)
    monkeypatch.setattr(wx, "MessageBox", lambda *args: wx.YES)
    dialog._on_end(None)
    calls.end_group_call.assert_called_once_with(2)
    calls.leave_group_call.assert_not_called()


def test_group_selection_tracks_participant_across_updates(windows):
    create, calls, _ = windows
    participants = calls.group_calls[2].participants
    for key in (1, 2):
        participants[key] = {"participant_id": {"@type": "messageSenderUser", "user_id": key}}
    dialog = create(group=True)
    dialog._list.SetSelection(1)
    participants[2]["is_speaking"] = True
    dialog._refresh_participants()
    assert dialog._list.GetStringSelection() == "User 2 — Speaking"
    del participants[1]
    dialog._refresh_participants()
    assert dialog._list.GetSelection() == 0
    assert dialog._list.GetStringSelection() == "User 2 — Speaking"


def test_main_window_call_history_stars_and_help(tmp_path):
    from concurrent.futures import Future
    from nvgram.services.client_service import ClientService
    from nvgram.services.settings_service import SettingsService
    from nvgram.ui.main_frame import MainFrame
    from nvgram.ui.call_tools import CallHistory, CallAudioDialog
    from nvgram.ui.starred import StarredDialog
    from nvgram.ui.shortcut_help import ShortcutHelp

    app = wx.App.Get() or wx.App(False)
    bus = EventBus()
    client = ClientService(bus)
    settings = SettingsService(None, tmp_path)
    calls = Mock()
    calls.calls, calls.group_calls = {}, {}
    calls.noise_levels = (2, 1)
    calls.diagnostics.return_value = "No active call audio."
    chat = Mock()
    messages = Mock()
    futures = []

    def schedule(task):
        if hasattr(task, "cr_code"):
            task.close()
        future = Future()
        futures.append(future)
        return future

    frame = MainFrame(
        bus, client, Mock(), chat, messages, Mock(), settings, calls, Mock(), schedule
    )
    try:
        frame.Show()
        client.chats[42] = {"title": "Alex", "type": {"@type": "chatTypePrivate", "user_id": 42}}
        client.options["my_id"] = 10
        history = CallHistory(frame)
        initial = futures[-1]
        history.missed.SetValue(True)
        history.load()
        call = {
            "chat_id": 42,
            "id": 22,
            "date": 1000000000,
            "content": {"@type": "messageCall", "duration": 30},
        }
        futures[-1].set_result({"messages": [call], "next_offset": "abc"})
        initial.set_result({"messages": []})
        app.Yield()
        assert history.more.IsEnabled() and history.call.IsEnabled()
        assert "Alex" in history.list.GetString(0)
        history.redial(None)
        calls.start_call.assert_called_once_with(42)
        history.Destroy()
        with CallAudioDialog(frame, calls, settings, bus) as audio:
            assert audio.choices[0].GetName() == "Microphone noise reduction"
            assert audio.stats.GetValue() == "No active call audio."
        settings.set_star(10, (42, 22), True)
        with StarredDialog(frame, 10) as stars:
            futures[-1].set_result(call)
            app.Yield()
            assert "Voice Call" in stars.preview.GetValue()
            stars.unstar(None)
            assert not settings.stars(10)
        with ShortcutHelp(frame) as help_dialog:
            help_dialog.search.SetValue("noise")
            assert help_dialog.results.GetCount() == 1
            assert "Ctrl+Alt+D" in help_dialog.results.GetString(0)
    finally:
        frame.Destroy()
        client.close()
        app.Yield()
