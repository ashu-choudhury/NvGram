"""The message action bar keeps the user's focus when a file's state changes.

Needs a running wx (and a display). Skips cleanly where either is missing,
which is the case on a plain Linux CI runner.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from nvgram.core.event_bus import EventBus
from nvgram.core.events import FileDownloadProgress
from nvgram.ui.chat_panel import ConversationPanel

_APP: wx.App | None = None


def _app() -> wx.App:
    global _APP
    if _APP is None:
        try:
            _APP = wx.App(False)
        except Exception as err:  # no display, or GTK already initialised
            pytest.skip(f"wx cannot start here: {err}")
    return _APP


def _document_message(path: str = "") -> dict:
    return {
        "id": 5,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {
            "@type": "messageDocument",
            "document": {
                "file_name": "report.pdf",
                "document": {
                    "id": 42,
                    "size": 1234,
                    "local": {
                        "path": path,
                        "is_downloading_completed": bool(path),
                        "is_downloading_active": False,
                    },
                    "remote": {"id": "r1", "unique_id": "u1"},
                },
            },
        },
    }


def _panel() -> tuple[wx.Frame, ConversationPanel]:
    _app()
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(users={1: {"first_name": "james"}}, chats={100: {"title": "T"}},
                             supergroups={}, basic_groups={}, online_counts={})
    noop = SimpleNamespace(
        playing_message_id=None,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
    )
    panel = ConversationPanel(
        frame,
        bus=bus,
        client=client,  # type: ignore[arg-type]
        chat_svc=noop,  # type: ignore[arg-type]
        msg_svc=noop,  # type: ignore[arg-type]
        secret_svc=noop,  # type: ignore[arg-type]
        call_svc=noop,  # type: ignore[arg-type]
        audio_svc=noop,  # type: ignore[arg-type]
        run_async=lambda _coro: None,
        on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    frame.Raise()
    wx.Yield()
    return frame, panel


def test_download_button_survives_its_own_state_change(tmp_path) -> None:
    frame, panel = _panel()
    try:
        msg = _document_message()
        panel._msg_list._model.set_messages([msg])
        panel._msg_list.select_row(0)
        panel._on_message_selected(msg)
        button = next(c for c in panel._msg_actions_panel.GetChildren() if c.GetLabel() == "Download")
        button.SetFocus()
        wx.Yield()
        assert wx.Window.FindFocus() is button

        panel._on_file_progress(
            FileDownloadProgress(
                file_id=42,
                local_path="",
                downloaded_size=0,
                expected_size=1234,
                is_downloading_active=True,
                is_downloading_completed=False,
            )
        )
        wx.Yield()

        # Same object, new label and accessible name, focus never moved.
        assert wx.Window.FindFocus() is button
        assert panel._action_ctrls == [button]
        assert button.GetLabel() == "Cancel download"
        assert button.GetName() == "Cancel download"
        assert wx.Window.FindFocus() is button

        path = tmp_path / "report.pdf"
        path.write_bytes(b"%PDF-1.4\n")
        panel._on_file_progress(
            FileDownloadProgress(
                file_id=42,
                local_path=str(path),
                downloaded_size=1234,
                expected_size=1234,
                is_downloading_active=False,
                is_downloading_completed=True,
            )
        )
        wx.Yield()

        assert panel._action_ctrls == [button]
        assert button.GetLabel() == "Open"
        assert button.GetName() == "Open"
        assert wx.Window.FindFocus() is button
        assert wx.Window.FindFocus() is not panel._input_ctrl
    finally:
        frame.Destroy()
        wx.Yield()


def test_a_vanished_action_hands_focus_to_the_message_list_not_the_composer() -> None:
    frame, panel = _panel()
    try:
        msg = _document_message()
        panel._msg_list._model.set_messages([msg])
        panel._msg_list.select_row(0)
        panel._on_message_selected(msg)
        button = next(c for c in panel._msg_actions_panel.GetChildren() if c.GetLabel() == "Download")
        button.SetFocus()
        wx.Yield()
        assert wx.Window.FindFocus() is button

        # The message no longer offers anything to do: the bar empties.
        panel._on_message_selected({"id": 5, "content": {"@type": "messageText",
                                                        "text": {"text": "hi", "entities": []}}})
        wx.Yield()

        for _ in range(20):
            wx.Yield()
            time.sleep(0.01)
        focus = wx.Window.FindFocus()
        assert focus is panel._msg_list
        assert focus is not panel._input_ctrl
        assert panel._action_ctrls == []
        assert not panel._msg_actions_panel.IsShown()
    finally:
        frame.Destroy()
        wx.Yield()
