from __future__ import annotations

from types import SimpleNamespace

import wx
import wx.adv

from nvgram.core.event_bus import EventBus
from nvgram.ui.chat_panel import ConversationPanel, extract_message_interactive_items
from nvgram.ui.message_formatting import format_chat_last_message, format_message_preview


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
        for _ in range(6):
            wx.MilliSleep(10)
            wx.Yield()
        assert panel._msg_list.get_selected_index() == 1
        cur_item = panel._msg_list.GetCurrentItem()
        assert panel._msg_list._model.GetRow(cur_item) == 1
        assert len(panel._msg_actions_panel.GetChildren()) == 0

        # Separator action button jumps to first unread (row 1)
        panel._msg_list.select_row(0)
        panel._jump_to_first_unread()
        assert panel._msg_list.get_selected_index() == 1
    finally:
        frame.Destroy()


def test_natural_message_previews_have_no_brackets_and_include_details() -> None:
    doc = {
        "content": {
            "@type": "messageDocument",
            "document": {"file_name": "nvgram-setup.exe"},
            "caption": {"text": "New beta build"},
        }
    }
    assert format_message_preview(doc) == "File: nvgram-setup.exe: New beta build"

    doc_no_cap = {
        "content": {
            "@type": "messageDocument",
            "document": {"file_name": "notes.txt"},
            "caption": {"text": ""},
        }
    }
    assert format_message_preview(doc_no_cap) == "File: notes.txt"

    voice = {"content": {"@type": "messageVoiceNote", "voice_note": {"duration": 75}}}
    assert format_message_preview(voice) == "Voice message, 1m 15s"

    call = {
        "is_outgoing": False,
        "content": {
            "@type": "messageCall",
            "is_video": False,
            "duration": 0,
            "discard_reason": {"@type": "callDiscardReasonMissed"},
        },
    }
    assert format_message_preview(call) == "Missed Voice Call"

    audio = {
        "content": {
            "@type": "messageAudio",
            "audio": {"performer": "Artist", "title": "Track 1", "file_name": "track.mp3"},
        }
    }
    assert format_message_preview(audio) == "Audio: Artist - Track 1"

    unknown = {"content": {"@type": "messageCustomAction"}}
    assert format_message_preview(unknown) == "Custom Action"


def test_chat_panel_formats_media_and_status_without_brackets() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel = _make_panel(app)
    try:
        msg = {
            "id": 30,
            "is_outgoing": True,
            "sender_id": {"@type": "messageSenderUser", "user_id": 1},
            "content": {
                "@type": "messageDocument",
                "document": {"file_name": "report.pdf", "document": {"id": 99}},
                "caption": {"text": "Q4 summary"},
            },
            "interaction_info": {
                "reactions": {
                    "reactions": [
                        {"type": {"@type": "reactionTypeEmoji", "emoji": "👍"}, "total_count": 2}
                    ]
                }
            },
            "reply_markup": {"@type": "replyMarkupInlineKeyboard", "rows": [[{"text": "Open"}]]},
        }
        formatted = panel._format_message(msg)
        assert "[" not in formatted and "]" not in formatted
        assert "File: report.pdf: Q4 summary" in formatted
        assert "Reactions: 👍 2" in formatted
        assert "1 button" in formatted
        assert "Sent" in formatted
    finally:
        frame.Destroy()


def test_chat_list_last_message_includes_author_except_channel_self() -> None:
    client = SimpleNamespace(
        users={1: {"first_name": "Alice", "last_name": "Smith"}},
        chats={200: {"id": 200, "title": "News Channel"}},
    )
    group_msg = {
        "is_outgoing": False,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": "Hello everyone"}},
    }
    assert format_chat_last_message(group_msg, client, chat={"id": 100}) == "Alice Smith: Hello everyone"

    own_msg = {
        "is_outgoing": True,
        "sender_id": {"@type": "messageSenderUser", "user_id": 99},
        "content": {"@type": "messageDocument", "document": {"file_name": "app.exe"}},
    }
    assert format_chat_last_message(own_msg, client, chat={"id": 100}) == "You: File: app.exe"

    channel_post = {
        "is_outgoing": False,
        "sender_id": {"@type": "messageSenderChat", "chat_id": 200},
        "content": {"@type": "messageText", "text": {"text": "Release 2.0"}},
    }
    assert format_chat_last_message(channel_post, client, chat={"id": 200}) == "Release 2.0"


def test_tab_enter_reply_jump_with_100_messages_and_unloaded_history() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel = _make_panel(app)
    try:
        frame.SetSize((800, 400))
        frame.Show()
        msgs = [
            {
                "id": i,
                "sender_id": {"@type": "messageSenderUser", "user_id": 1},
                "content": {"@type": "messageText", "text": {"text": f"msg {i}"}},
            }
            for i in range(1, 101)
        ]
        msgs[13]["reply_to"] = {"@type": "messageReplyToMessage", "chat_id": 100, "message_id": 5}
        panel._msg_list.set_messages(msgs, select_index=13)
        panel._on_message_selected(msgs[13])
        panel._msg_list.SetFocus()
        for _ in range(5):
            wx.Yield()

        sim = wx.UIActionSimulator()
        sim.Char(wx.WXK_TAB)
        for _ in range(5):
            wx.Yield()
        assert isinstance(wx.Window.FindFocus(), wx.adv.HyperlinkCtrl)

        sim.Char(wx.WXK_RETURN)
        for _ in range(10):
            wx.MilliSleep(10)
            wx.Yield()

        assert panel._msg_list.get_selected_index() == 4
        assert panel._msg_list._model.GetRow(panel._msg_list.GetCurrentItem()) == 4
        assert panel._msg_list.HasFocus()
        assert len(panel._msg_actions_panel.GetChildren()) == 0

        # Pressing Down Arrow from the jumped-to row (4) must move to row 5, not back to 14
        sim.Char(wx.WXK_DOWN)
        for _ in range(5):
            wx.Yield()
        assert panel._msg_list.get_selected_index() == 5

        # Also test jumping when the replied message is older than the loaded slice
        older_window = [
            {
                "id": i,
                "sender_id": {"@type": "messageSenderUser", "user_id": 1},
                "content": {"@type": "messageText", "text": {"text": f"msg {i}"}},
            }
            for i in range(1, 20)
        ]
        panel._apply_jumped_history(100, older_window, 5)
        for _ in range(5):
            wx.Yield()
        assert panel._msg_list.get_selected_index() == 4
        assert panel._msg_list.get_selected_message()["id"] == 5
        assert panel._msg_list.HasFocus()
    finally:
        frame.Destroy()


def test_saved_messages_omits_sender_prefix_and_missing_self_uses_you() -> None:
    app = wx.App.Get() or wx.App(False)
    frame, panel = _make_panel(app)
    try:
        panel._client.options = {"my_id": 42}
        panel._client.chats[42] = {
            "id": 42,
            "type": {"@type": "chatTypePrivate", "user_id": 42},
            "last_read_outbox_message_id": 0,
        }
        panel._chat_id = 42
        msg = {
            "id": 50,
            "is_outgoing": True,
            "sender_id": {"@type": "messageSenderUser", "user_id": 0},
            "content": {"@type": "messageText", "text": {"text": "note to self"}},
        }
        assert panel._format_message(msg) == "note to self. Sent"

        panel._chat_id = 100
        assert panel._format_message(msg) == "You: note to self. Sent"
    finally:
        frame.Destroy()
