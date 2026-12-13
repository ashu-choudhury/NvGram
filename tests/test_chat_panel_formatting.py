from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import wx
import wx.adv

from nvgram.core.event_bus import EventBus
from nvgram.ui.chat_panel import ConversationPanel, extract_message_interactive_items


def _make_panel(app: wx.App) -> tuple[wx.Frame, ConversationPanel]:
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        users={
            1: {"first_name": "james"},
            2: {"first_name": "Spaceman"},
        },
        chats={
            100: {"title": "MUDs Group", "last_read_outbox_message_id": 0},
        },
        supergroups={},
        basic_groups={},
        online_counts={},
    )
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
    return frame, panel


def test_extract_interactive_items_unread_separator() -> None:
    sep = {"id": -1, "@type": "unread_separator", "unread_count": 5}
    assert extract_message_interactive_items(sep) == []


def test_extract_interactive_items_reply_link_first() -> None:
    msg = {
        "id": 21,
        "reply_to": {"@type": "messageReplyToMessage", "chat_id": 100, "message_id": 20},
        "content": {
            "@type": "messageText",
            "text": {"text": "Check https://example.com", "entities": []},
        },
    }
    items = extract_message_interactive_items(
        msg,
        reply_info={"sender": "james", "snippet": "if i created a muds..."},
    )
    assert items[0]["kind"] == "jump_reply"
    assert items[0]["label"] == "Reply to james: if i created a muds..."
    assert items[0]["message_id"] == 20
    assert items[1]["kind"] == "url"


def test_unread_separator_formatting_has_no_dashes() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel = _make_panel(app)
    try:
        assert panel._format_message({"id": -1, "@type": "unread_separator", "unread_count": 197}) == (
            "Separator: 197 Unread Messages"
        )
        assert panel._format_message({"id": -1, "@type": "unread_separator", "unread_count": 1}) == (
            "Separator: 1 Unread Message"
        )
        assert panel._format_message({"id": -1, "@type": "unread_separator", "unread_count": 0}) == (
            "Separator: Unread Messages"
        )
    finally:
        frame.Destroy()


def test_reply_formatting_and_jump_to_replied_message() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel = _make_panel(app)
    try:
        orig = {
            "id": 20,
            "sender_id": {"@type": "messageSenderUser", "user_id": 1},
            "content": {
                "@type": "messageText",
                "text": {"text": "if i created a muds telegram group, who would be interested?"},
            },
        }
        reply = {
            "id": 21,
            "sender_id": {"@type": "messageSenderUser", "user_id": 2},
            "reply_to": {"@type": "messageReplyToMessage", "chat_id": 100, "message_id": 20},
            "content": {
                "@type": "messageText",
                "text": {"text": "I already have one"},
            },
        }
        sep = {"id": -1, "@type": "unread_separator", "unread_count": 2}
        panel._msg_list.set_messages([sep, orig, reply], select_index=2)

        formatted = panel._format_message(reply)
        assert formatted.startswith("Spaceman: Reply to james: if i created a muds telegram")
        assert formatted.endswith(". I already have one")
        assert "[" not in formatted and "]" not in formatted
        assert "---" not in formatted

        # Reply action link is a HyperlinkCtrl in _msg_actions_panel and jumps to row 1 (orig)
        btns = panel._msg_actions_panel.GetChildren()
        assert len(btns) == 1
        assert isinstance(btns[0], wx.adv.HyperlinkCtrl)
        assert btns[0].GetLabel().startswith("Reply to james: if i created a muds telegram")

        panel._activate_interactive_item(
            {"kind": "jump_reply", "message_id": 20, "chat_id": 100}
        )
        wx.Yield()
        assert panel._msg_list.get_selected_index() == 1
        cur_item = panel._msg_list.GetCurrentItem()
        assert panel._msg_list._model.GetRow(cur_item) == 1

        # Separator action button jumps to first unread (row 1)
        panel._msg_list.select_row(0)
        panel._jump_to_first_unread()
        assert panel._msg_list.get_selected_index() == 1
    finally:
        frame.Destroy()
