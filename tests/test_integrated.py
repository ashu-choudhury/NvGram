"""Integrated edition release, updater, messaging and Linux UI regression tests."""

from concurrent.futures import Future
import hashlib
from io import BytesIO
from pathlib import Path
import tomllib
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
import wx

from nvgram import APP_TITLE, __version__
from nvgram.core.event_bus import EventBus
from nvgram.core.events import ChatDraftUpdated, TDLibUpdateEvent
from nvgram.services import updater
from nvgram.services.client_service import ClientService
from nvgram.services.integrated import draft_stats, draft_text, next_unread, search_rows
from nvgram.services.message_service import MessageService
from nvgram.services.settings_service import SettingsService
from nvgram.ui.integrated import Picker
from nvgram.ui.main_frame import MainFrame
from nvgram.ui.message_formatting import format_message_body


def test_version_and_metadata_match():
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    assert project["version"] == __version__
    assert APP_TITLE == "NVGram Integrated " + __version__


def release(version="2.0.3", **kwargs):
    return {
        "tag_name": "integrated-v" + version,
        "assets": [{"name": f"nvgram-{version}-py3-none-any.whl", "digest": "sha256:" + "a" * 64}],
        **kwargs,
    }


def test_update_channel_order():
    rows = [
        release("2.0.10"),
        release("2.0.9"),
        release("3.0.0", prerelease=True),
        release("3.0.1", draft=True),
        {"tag_name": "v4.0.1"},
    ]
    assert updater.select_release(rows, "2.0.2").version == "2.0.10"
    assert updater.select_release(rows, "2.0.10") is None
    with pytest.raises(ValueError):
        updater.select_release([release(assets=[])], "2.0.2")


def package(extra=None):
    raw = BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("nvgram/__init__.py", '__version__ = "2.0.3"')
        z.writestr("nvgram/app.py", "ready = True")
        if extra:
            z.writestr(extra, "extra")
    return raw.getvalue()


def test_update_staging_and_rejection(tmp_path, monkeypatch):
    root = tmp_path / "updates"
    data = package()
    monkeypatch.setattr(updater, "__version__", "2.0.2")
    monkeypatch.setattr(updater, "fetch", lambda url, size: data)
    item = updater.Release("2.0.3", hashlib.sha256(data).hexdigest(), "")
    updater.stage(item, root)
    active = (root / "current").resolve()
    assert (active / "nvgram/app.py").is_file()
    data = package("../outside")
    with pytest.raises(ValueError, match="checksum"):
        updater.stage(item, root)
    with pytest.raises(ValueError, match="Unsafe"):
        updater.stage(updater.Release("2.0.3", hashlib.sha256(data).hexdigest(), ""), root)
    assert (root / "current").resolve() == active
    assert not (root / "outside").exists()


@pytest.mark.asyncio
async def test_current_draft_and_mention_update():
    bus = EventBus()
    client = ClientService(bus)
    drafts = []
    bus.subscribe(ChatDraftUpdated, drafts.append, weak=False)
    client.chats[10] = {}
    draft = {"content": {"text": {"text": "saved"}}}
    await bus.publish(
        TDLibUpdateEvent("updateChatDraftMessage", {"chat_id": 10, "draft_message": draft})
    )
    assert drafts[-1].draft_text == "saved"
    assert draft_text({"input_message_text": {"text": {"text": "old"}}}) == "old"
    await bus.publish(
        TDLibUpdateEvent("updateChatUnreadMentionCount", {"chat_id": 10, "unread_mention_count": 3})
    )
    assert client.chats[10]["unread_mention_count"] == 3
    client.close()


@pytest.mark.asyncio
async def test_online_delivery_and_dice():
    gateway = AsyncMock()
    svc = MessageService(gateway)
    await svc.send_text(40, "hello", when_online=True, reply_to_message_id=12)
    payload = gateway.request.call_args.args[0]
    assert payload["options"]["scheduling_state"]["@type"] == "messageSchedulingStateSendWhenOnline"
    assert payload["reply_to"]["message_id"] == 12
    with pytest.raises(ValueError):
        await svc.send_text(40, "hello", schedule_date=123, when_online=True)
    await svc.send_dice(40, "🎲", 42)
    msg = gateway.request.call_args.args[0]
    assert msg["topic_id"]["forum_topic_id"] == 42
    assert msg["input_message_content"]["clear_draft"] is False
    assert "6" in format_message_body(
        {"content": {"@type": "messageDice", "emoji": "🎲", "value": 6}}
    )


def test_navigation_and_statistics():
    chats = [{"id": 10, "unread_count": 2}, {"id": 20, "is_marked_as_unread": True}]
    assert next_unread(chats, 10) == 20
    assert next_unread(chats, 20) == 10
    assert next_unread(chats[:1], 10) is None
    assert search_rows(["2026 Alex photo", "2026 Jane text"], "PHOTO Alex") == [0]
    assert draft_stats("a\n🎲") == "3 characters, 2 words, 2 lines"


@pytest.fixture
def main_window(tmp_path):
    app = wx.App.Get() or wx.App(False)
    bus = EventBus()
    client = ClientService(bus)
    client.options["my_id"] = 5
    settings = SettingsService(None, tmp_path)

    def run(task):
        if hasattr(task, "cr_code"):
            task.close()
        return Future()

    main = MainFrame(bus, client, Mock(), Mock(), Mock(), Mock(), settings, Mock(), Mock(), run)
    main._chat_svc.can_start_or_join_call.return_value = True
    client.chats[42] = {
        "id": 42,
        "title": "Alex",
        "type": {"@type": "chatTypePrivate", "user_id": 42},
    }
    main.Show()
    main.open_chat_by_id(42)
    app.Yield()
    try:
        yield main
    finally:
        main.Destroy()
        client.close()
        app.Yield()


def test_menu_filter_and_preferences(main_window, monkeypatch):
    main = main_window
    ui = main.integrated
    assert ui.recent == [42]
    ui.favorite()
    assert ui.prefs.favorites == {"5": [42]}
    ui.favorite()
    assert ui.prefs.favorites["5"] == []
    ui.toggle("private_previews")
    assert ui.prefs.private_previews
    ui.toggle("ctrl_enter")
    ui.panel._input_ctrl.ChangeValue("hello")
    key = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
    key.SetKeyCode(wx.WXK_RETURN)
    ui.panel._on_input_key(key)
    assert "\n" in ui.panel._input_ctrl.GetValue()
    monkeypatch.setattr(ui, "pick", lambda *a: 2)
    ui.quiet()
    assert ui.prefs.quiet_until > 0
    ui.choose_zoom()
    assert ui.prefs.zoom == 4
    with Picker(main, "Find", ["one", "two", "one"]) as dlg:
        dlg.query.SetValue("one")
        assert dlg.indices == [0, 2]
        dlg.query.SetValue("missing")
        assert not dlg.ok.IsEnabled()


def test_range_navigation_and_reminder(main_window, monkeypatch):
    ui = main_window.integrated
    messages = [
        {"id": i, "content": {"@type": "messageText", "text": {"text": str(i)}}}
        for i in (10, 20, 30)
    ]
    view = ui.panel._msg_list
    view.set_messages(messages, select_index=0)
    ui.range_select()
    view.select_row(2)
    ui.range_select()
    assert ui.panel._selected_ids == {10, 20, 30}
    ui.clear_selection()
    assert not ui.panel._selected_ids
    ui.panel._jump_to_message_id(10)
    wx.Yield()
    assert view.get_selected_message()["id"] == 10
    ui.back()
    wx.Yield()
    assert view.get_selected_message()["id"] == 30
    ui.review(2)
    assert "20" in main_window.GetStatusBar().GetStatusText()
    monkeypatch.setattr(wx, "GetNumberFromUser", lambda *a: 15)
    ui.remind()
    assert ui.prefs.reminders["5"][0][1:] == (42, 30)


def test_quick_reply_and_switching_drafts(main_window, monkeypatch):
    ui = main_window.integrated
    choices = iter([0, 2])
    monkeypatch.setattr(ui, "pick", lambda *args: next(choices))
    monkeypatch.setattr(wx, "GetTextFromUser", lambda *args: "Hello")
    ui.templates()
    ui.templates()
    assert ui.panel._input_ctrl.GetValue() == "Hello"
    ui.client.chats[43] = dict(
        ui.client.chats[42], id=43, draft_message={"content": {"text": {"text": "new draft"}}}
    )
    main_window.open_chat_by_id(43)
    assert ui.panel._input_ctrl.GetValue() == "new draft"
    ui.panel._chat_svc.set_chat_draft.assert_called_with(42, "Hello", 0)
    assert not ui.panel._draft_timer.IsRunning()


def test_calendar_and_preview(main_window):
    from nvgram.ui.schedule_dialog import ScheduleSendDialog
    with ScheduleSendDialog(main_window) as dlg:
        dlg._presets.SetSelection(5)
        dlg.date.SetValue(wx.DateTime.Now() + wx.DateSpan(days=1))
        dlg.preview.SetSelection(4)
        dlg.repeat.SetSelection(1)
        dlg.EndModal = Mock()
        dlg._on_ok(None)
        assert dlg.options["preview"] == "large"
        assert dlg.options["repeat_days"] == 1


def test_message_menu_keys_and_reaction(main_window, monkeypatch):
    panel = main_window._conv_panel
    view = panel._msg_list
    msg = {"id": 77, "content": {"@type":"messageText","text":{"text":"hello"}},
           "interaction_info":{"reactions":{"reactions":[{"is_chosen":True,
              "type":{"@type":"reactionTypeEmoji","emoji":"👍"}}]}}}
    view.set_messages([msg], select_index=0)
    def popup(menu):
        labels = [i.GetItemLabelText() for i in menu.GetMenuItems()]
        assert {"Reply","Copy Text","React"} <= set(labels)
        sub = menu.FindItemByPosition(labels.index("React")).GetSubMenu()
        assert sub.FindItemByPosition(0).GetItemLabelText().startswith("Remove")
    monkeypatch.setattr(view, "PopupMenu", popup)
    for key in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU, wx.WXK_F10):
        event = Mock()
        event.GetKeyCode.return_value = key
        event.ShiftDown.return_value = True
        panel._on_msg_list_key(event)
        event.Skip.assert_not_called()


def test_tab_preview_then_open(main_window, monkeypatch):
    panel = main_window._conv_panel
    url = "https://example.org/article?x=1&y=two"
    launch = Mock(return_value=True)
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", launch)
    msg = {"id": 78, "content": {"@type": "messageText", "text":{"text":"Article"},
           "link_preview":{"url":url, "title":"News"}}}
    panel._msg_list.set_messages([msg], select_index=0)
    panel._msg_list.SetFocus()
    app = wx.App.Get()
    app.Yield()
    sim = wx.UIActionSimulator()
    sim.Char(wx.WXK_TAB)
    wx.MilliSleep(40)
    app.Yield()
    ctrl = wx.Window.FindFocus()
    assert url in ctrl.GetName() and "News" in ctrl.GetName()
    launch.assert_not_called()
    sim.Char(wx.WXK_RETURN)
    wx.MilliSleep(40)
    app.Yield()
    launch.assert_called_once_with(url)
    panel._open_destination("file:///tmp/blocked")
    assert launch.call_count == 1
