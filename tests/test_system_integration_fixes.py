"""Tests for clipboard paste, button mnemonics, Ctrl+R recording UI, and optimistic sends."""

from __future__ import annotations

import types
from pathlib import Path

import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import NewMessageReceived
from nvgram.media.audio_service import AudioService
from nvgram.ui.chat_panel import (
    ConversationPanel,
    extract_clipboard_raw_paths,
    is_clipboard_svg_markup,
    parse_clipboard_plain_text_files,
    parse_clipboard_uri_list,
)


def _make_panel(app: wx.App) -> tuple[wx.Frame, ConversationPanel, list]:
    frame = wx.Frame(None)
    bus = EventBus()
    client = types.SimpleNamespace(
        options={"my_id": 42},
        chats={100: {"id": 100, "title": "Test Chat", "type": {"@type": "chatTypePrivate", "user_id": 7}}},
        users={42: {"first_name": "Me"}, 7: {"first_name": "Peer"}},
    )
    coros: list = []

    def run_async(coro):
        coros.append(coro)
        return None

    async def _noop(*_a, **_kw):
        return None

    chat_svc = types.SimpleNamespace(
        mark_all_as_read=_noop,
        set_chat_draft=_noop,
        close_chat=_noop,
        get_chat_history=_noop,
    )
    msg_svc = types.SimpleNamespace(
        send_text=_noop,
        send_voice_note=_noop,
        parse_markdown_entities=_noop,
    )
    audio_svc = types.SimpleNamespace(
        is_recording=False,
        playing_message_id=None,
        start_recording=lambda: setattr(audio_svc, "is_recording", True),
        stop_recording=_noop,
        cancel_recording=lambda: (
            setattr(audio_svc, "is_recording", False) or True
        ),
        seek_relative=lambda _s: False,
        cycle_playback_speed=lambda: 1.0,
    )

    panel = ConversationPanel(
        frame,
        bus=bus,
        client=client,
        chat_svc=chat_svc,
        msg_svc=msg_svc,
        secret_svc=types.SimpleNamespace(),
        call_svc=types.SimpleNamespace(),
        audio_svc=audio_svc,
        run_async=run_async,
        on_back=lambda: None,
    )
    panel._chat_id = 100
    return frame, panel, coros


def test_parse_clipboard_uri_list(tmp_path: Path) -> None:
    f1 = tmp_path / "hello world.png"
    f1.write_bytes(b"png")
    f2 = tmp_path / "doc.pdf"
    f2.write_bytes(b"pdf")

    uri_list = (
        "# comment\n"
        f"file://{str(f1).replace(' ', '%20')}\n"
        f"file://{f2}\n"
        f"file://{f2}\n"
        "file:///nonexistent/path/missing.txt\n"
        "https://example.com/ignored\n"
    )
    assert parse_clipboard_uri_list(uri_list) == [str(f1), str(f2)]

    gnome = f"copy\nfile://{f2}\n".encode("utf-8")
    assert parse_clipboard_uri_list(gnome) == [str(f2)]

    gnome_cut = f"cut\nfile://{f1}\n".encode("utf-8")
    assert parse_clipboard_uri_list(gnome_cut) == [str(f1)]


def test_parse_clipboard_plain_text_files(tmp_path: Path) -> None:
    f1 = tmp_path / "photo 1.png"
    f1.write_bytes(b"png")
    assert parse_clipboard_plain_text_files(str(f1)) == [str(f1)]
    assert parse_clipboard_plain_text_files(f"file://{str(f1).replace(' ', '%20')}\n") == [str(f1)]
    assert parse_clipboard_plain_text_files("hello world") == []
    assert parse_clipboard_plain_text_files("/nonexistent/file.txt") == []
    assert extract_clipboard_raw_paths("copy\nfile:///home/user/test%20file.pdf\n") == [
        "/home/user/test file.pdf"
    ]


def test_is_clipboard_svg_markup() -> None:
    assert is_clipboard_svg_markup('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    assert is_clipboard_svg_markup('<?xml version="1.0"?><svg></svg>')
    assert not is_clipboard_svg_markup("just normal text")
    assert not is_clipboard_svg_markup("<div>not svg</div>")
    assert not is_clipboard_svg_markup("<svg>unclosed")


def test_composer_and_header_buttons_have_no_mnemonics() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        for child in panel.GetChildren():
            if isinstance(child, wx.Button):
                assert "&" not in child.GetLabel(), f"Button still has mnemonic: {child.GetLabel()}"
    finally:
        for c in coros:
            c.close()
        frame.Destroy()


def test_voice_recording_ui_hides_and_restores_composer_immediately() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        assert panel._input_ctrl.IsShown()
        assert panel._attach_btn.IsShown()
        assert not hasattr(panel, "_more_btn")
        assert not hasattr(panel, "_send_btn")
        assert panel._voice_msg_btn.GetLabel() == "Voice Message"

        # Typing switches the unified button to Send; clearing flips it back.
        panel._input_ctrl.SetValue("hello")
        wx.Yield()
        assert panel._voice_msg_btn.GetLabel() == "Send"
        panel._input_ctrl.SetValue("")
        wx.Yield()
        assert panel._voice_msg_btn.GetLabel() == "Voice Message"

        # Start recording
        panel._on_toggle_voice_record(None)
        assert panel._audio_svc.is_recording
        assert not panel._input_ctrl.IsShown()
        assert not panel._attach_btn.IsShown()
        assert not panel._input_ctrl.IsEnabled()
        assert panel._voice_msg_btn.GetLabel() == "Stop and Send Recording"

        # Stop & send recording — UI restores IMMEDIATELY without waiting for async finish
        panel._audio_svc.is_recording = True
        panel._on_toggle_voice_record(None)
        assert panel._input_ctrl.IsShown()
        assert panel._attach_btn.IsShown()
        assert panel._input_ctrl.IsEnabled()
        assert panel._voice_msg_btn.GetLabel() == "Voice Message"

        # Optimistic voice message inserted immediately
        msgs = panel._msg_list._model.messages
        assert len(msgs) == 1
        assert msgs[0].get("_nvgram_optimistic") is True
        assert msgs[0]["content"]["@type"] == "messageVoiceNote"
    finally:
        for c in coros:
            c.close()
        frame.Destroy()


def test_optimistic_text_message_swaps_in_place_on_new_message() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        panel._input_ctrl.SetValue("hi there")
        panel._on_send(None)

        msgs = panel._msg_list._model.messages
        assert len(msgs) == 1
        assert msgs[0].get("_nvgram_optimistic") is True
        assert msgs[0]["content"]["text"]["text"] == "hi there"

        real_msg = {
            "@type": "message",
            "id": 999,
            "chat_id": 100,
            "is_outgoing": True,
            "date": 1700000000,
            "sender_id": {"@type": "messageSenderUser", "user_id": 42},
            "content": {"@type": "messageText", "text": {"text": "hi there", "entities": []}},
        }
        panel._on_new_message(NewMessageReceived(chat_id=100, message=real_msg))

        assert len(panel._msg_list._model.messages) == 1
        assert panel._msg_list._model.messages[0]["id"] == 999
        assert not panel._msg_list._model.messages[0].get("_nvgram_optimistic")
    finally:
        for c in coros:
            c.close()
        frame.Destroy()


def test_audio_service_cancel_recording() -> None:
    closed = []

    class FakeStream:
        def stop(self):
            closed.append("stop")

        def close(self):
            closed.append("close")

    svc = AudioService(bus=EventBus())
    assert svc.cancel_recording() is False
    svc._recording_stream = FakeStream()
    svc._recorded_chunks = [b"abc"]
    assert svc.cancel_recording() is True
    assert svc._recording_stream is None
    assert svc._recorded_chunks == []
    assert closed == ["stop", "close"]


def test_call_message_has_call_back_button() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        call_msg = {
            "id": 500,
            "sender_id": {"@type": "messageSenderUser", "user_id": 7},
            "content": {"@type": "messageCall", "duration": 12, "discard_reason": {"@type": "callDiscardReasonHungUp"}},
        }
        panel._on_message_selected(call_msg)
        labels = [c.GetLabel() for c in panel._msg_actions_panel.GetChildren() if isinstance(c, wx.Button)]
        assert "Call Back" in labels
    finally:
        for c in coros:
            c.close()
        frame.Destroy()


def test_synthesize_notes_pcm_no_numpy() -> None:
    pcm = AudioService._synthesize_notes_pcm(((523.25, 0.045), (783.99, 0.065)), sample_rate=48000)
    assert isinstance(pcm, bytes)
    assert len(pcm) > 0
    assert len(pcm) % 2 == 0


def test_tab_and_shift_tab_traverse_all_message_actions() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        frame.SetSize((900, 600))
        frame.Show()
        msg = {
            "id": 10,
            "sender_id": {"@type": "messageSenderUser", "user_id": 42},
            "forward_info": {"origin": {"@type": "messageOriginUser", "sender_user_id": 42}},
            "content": {
                "@type": "messageText",
                "text": {"text": "Check https://github.com/example/repo", "entities": []},
                "link_preview": {"url": "https://github.com/example/repo", "title": "GitHub"},
            },
        }
        panel._msg_list.set_messages([msg], select_index=0)
        panel._on_message_selected(msg)
        panel._msg_list.SetFocus()
        for _ in range(5):
            wx.Yield()

        children = [
            c for c in panel._msg_actions_panel.GetChildren() if c.IsShown() and c.AcceptsFocus()
        ]
        assert len(children) == 2

        sim = wx.UIActionSimulator()
        sim.Char(wx.WXK_TAB)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[0]

        sim.Char(wx.WXK_TAB)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[1]

        sim.Char(wx.WXK_TAB)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is panel._input_ctrl

        sim.Char(wx.WXK_TAB, wx.MOD_SHIFT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[1]

        sim.Char(wx.WXK_TAB, wx.MOD_SHIFT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[0]

        sim.Char(wx.WXK_TAB, wx.MOD_SHIFT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is panel._msg_list
    finally:
        for c in coros:
            c.close()
        frame.Destroy()


def test_arrow_keys_stay_contained_in_message_actions() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel, coros = _make_panel(app)
    try:
        frame.SetSize((900, 600))
        frame.Show()
        msg = {
            "id": 11,
            "sender_id": {"@type": "messageSenderUser", "user_id": 42},
            "content": {
                "@type": "messageText",
                "text": {
                    "text": "Visit https://github.com/example/repo or email test@example.com",
                    "entities": [
                        {"offset": 6, "length": 31, "type": {"@type": "textEntityTypeUrl"}},
                        {"offset": 47, "length": 16, "type": {"@type": "textEntityTypeEmailAddress"}},
                    ],
                },
            },
        }
        panel._msg_list.set_messages([msg], select_index=0)
        panel._on_message_selected(msg)
        children = [
            c for c in panel._msg_actions_panel.GetChildren() if c.IsShown() and c.AcceptsFocus()
        ]
        assert len(children) == 2

        children[0].SetFocus()
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[0]

        sim = wx.UIActionSimulator()
        # Left at the first link must stay on the first link instead of escaping the panel.
        sim.Char(wx.WXK_LEFT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[0]

        # Right moves to the second link, and Right at the last link stays put.
        sim.Char(wx.WXK_RIGHT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[1]

        sim.Char(wx.WXK_RIGHT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[1]

        # Left moves back to the first link.
        sim.Char(wx.WXK_LEFT)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is children[0]

        # Up returns to the message list.
        sim.Char(wx.WXK_UP)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is panel._msg_list

        # Down from a link moves forward to the message composer.
        children[0].SetFocus()
        for _ in range(5):
            wx.Yield()
        sim.Char(wx.WXK_DOWN)
        for _ in range(5):
            wx.Yield()
        assert wx.Window.FindFocus() is panel._input_ctrl
    finally:
        for c in coros:
            c.close()
        frame.Destroy()
