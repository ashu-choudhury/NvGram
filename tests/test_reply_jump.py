"""Clicking a reply header lands on the replied-to message.

The reply reference is a Tab-focusable control in the message action bar; Enter
on it activates the same item this test activates. The interesting case is the
one the user hit: the message he was reading is inside the newly loaded window
too, so the remembered scroll position used to win over the jump and nothing
moved.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from nvgram.core.event_bus import EventBus
from nvgram.ui.chat_panel import ConversationPanel

_APP: wx.App | None = None


def _app() -> wx.App:
    global _APP
    if _APP is None:
        _APP = wx.App(False)
    return _APP


def _pump() -> None:
    for _ in range(20):
        wx.Yield()
        time.sleep(0.01)


def _message(mid: int, reply_to: int = 0) -> dict:
    msg = {
        "@type": "message",
        "id": mid,
        "chat_id": 100,
        "is_outgoing": False,
        "date": 1700000000,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": f"message {mid}", "entities": []}},
    }
    if reply_to:
        msg["reply_to"] = {
            "@type": "messageReplyToMessage",
            "chat_id": 100,
            "message_id": reply_to,
        }
    return msg


class _FakeMessages:
    def __init__(self, page: list[dict]) -> None:
        self.page = page
        self.calls: list[dict] = []

    async def get_chat_history(self, chat_id, from_message_id=0, offset=0, limit=50):
        self.calls.append({"from": from_message_id, "offset": offset, "limit": limit})
        return list(self.page)

    async def get_message(self, chat_id, message_id):
        return next((m for m in self.page if int(m["id"]) == int(message_id)), None)


class _FakeChats:
    async def open_chat(self, chat_id):
        return None

    async def close_chat(self, *_a, **_k):
        return None

    async def set_chat_draft(self, *_a, **_k):
        return None

    async def send_chat_action(self, *_a, **_k):
        return None

    def can_start_or_join_call(self, _chat_id):
        return False

    async def mark_all_as_read(self, *_a, **_k):
        return None


def _panel(page: list[dict], anchor_id: int = 0):
    _app()
    frame = wx.Frame(None, size=(900, 500))
    bus = EventBus()
    client = SimpleNamespace(
        users={1: {"first_name": "james"}},
        chats={100: {"title": "T", "last_message": {"id": 600}}},
        supergroups={}, basic_groups={}, online_counts={},
    )
    msg_svc = _FakeMessages(page)
    prefs = SimpleNamespace(chat_anchors={"100": [anchor_id, 0]} if anchor_id else {})
    pending: list = []
    panel = ConversationPanel(
        frame, bus=bus, client=client, chat_svc=_FakeChats(), msg_svc=msg_svc, secret_svc=None,
        call_svc=SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False),
        audio_svc=SimpleNamespace(playing_message_id=None), run_async=pending.append,
        on_back=lambda: None, preferences=prefs, save_preferences=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    frame.Raise()
    _pump()
    return frame, panel, msg_svc, pending


def _run_pending(pending: list) -> None:
    for item in list(pending):
        if inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def _select(panel, row: int) -> None:
    panel._msg_list.select_row(row)
    panel._msg_list._notify_selection()
    _pump()


def _click_reply_header(panel, target_id: int, pending: list) -> None:
    """Enter on the reply control, which is what the action bar does."""
    panel._activate_interactive_item(
        {"kind": "jump_reply", "label": "Reply to james", "value": str(target_id),
         "message_id": target_id, "chat_id": 100}
    )
    _run_pending(pending)
    # The load ends with a CallAfter that applies the window and moves the cursor.
    for _ in range(6):
        _pump()


def _selected_id(panel) -> int:
    msg = panel._msg_list.get_selected_raw_message()
    return int(msg["id"]) if msg else 0


def test_clicking_a_reply_header_jumps_backwards() -> None:
    page = [_message(i) for i in range(95, 146)]
    frame, panel, msg_svc, pending = _panel(page, anchor_id=130)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 151)])
        _select(panel, 30)          # the row he is reading: 130
        assert _selected_id(panel) == 130

        _click_reply_header(panel, 120, pending)

        assert _selected_id(panel) == 120, "the reply target, not the row he was on"
        assert panel._preferences.chat_anchors["100"][0] == 120, (
            "the remembered position follows the jump, or the next open undoes it"
        )
    finally:
        frame.Destroy()
        _pump()


def test_clicking_a_reply_header_jumps_forwards() -> None:
    page = [_message(i) for i in range(165, 201)]
    frame, panel, msg_svc, pending = _panel(page, anchor_id=185)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(150, 191)])
        _select(panel, 35)          # 185
        assert _selected_id(panel) == 185

        _click_reply_header(panel, 190, pending)

        assert _selected_id(panel) == 190
    finally:
        frame.Destroy()
        _pump()


def test_a_reply_target_outside_the_window_is_fetched_and_landed_on() -> None:
    page = [_message(i) for i in range(375, 426)]
    frame, panel, msg_svc, pending = _panel(page)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 151)])
        _select(panel, 10)

        _click_reply_header(panel, 400, pending)

        assert _selected_id(panel) == 400
        assert any(call["from"] == 400 for call in msg_svc.calls), (
            "the window is fetched around the target, not the newest page"
        )
    finally:
        frame.Destroy()
        _pump()


def test_a_reply_target_that_is_gone_says_so(monkeypatch) -> None:
    frame, panel, msg_svc, pending = _panel([])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 151)])
        _select(panel, 10)
        spoken: list[str] = []
        monkeypatch.setattr(
            panel._bus, "publish_soon", lambda event: spoken.append(getattr(event, "text", ""))
        )

        _click_reply_header(panel, 900, pending)

        assert any("no longer available" in text for text in spoken), spoken
    finally:
        frame.Destroy()
        _pump()


def test_a_missing_reply_target_with_unread_messages_still_says_so(monkeypatch) -> None:
    page = [_message(i) for i in range(100, 121)]
    frame, panel, msg_svc, pending = _panel(page)
    try:
        panel._client.chats[100]["unread_count"] = 5
        panel._client.chats[100]["last_read_inbox_message_id"] = 110
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 121)])
        _select(panel, 5)
        spoken: list[str] = []
        monkeypatch.setattr(
            panel._bus, "publish_soon", lambda event: spoken.append(getattr(event, "text", ""))
        )

        _click_reply_header(panel, 900, pending)

        assert any("no longer available" in text for text in spoken), spoken
    finally:
        frame.Destroy()
        _pump()


def test_jump_to_most_recent_outranks_remembered_anchor() -> None:
    page = [_message(i) for i in range(100, 151)]
    frame, panel, msg_svc, pending = _panel(page, anchor_id=120)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 20)
        panel._on_go_to_most_recent(None)
        _run_pending(pending)
        for _ in range(6):
            _pump()

        assert _selected_id(panel) == 150
    finally:
        frame.Destroy()
        _pump()
