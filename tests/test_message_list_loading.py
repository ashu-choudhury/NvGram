"""The message list keeps a real buffer of history on both sides of the cursor."""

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
        try:
            _APP = wx.App(False)
        except Exception as err:
            pytest.skip(f"wx cannot start here: {err}")
    return _APP


def _pump() -> None:
    for _ in range(20):
        wx.Yield()
        time.sleep(0.01)


def _message(mid: int) -> dict:
    return {
        "id": mid,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": f"message {mid}", "entities": []}},
    }


class _FakeMessages:
    """Records each history request and answers with the queued pages."""

    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = pages
        self.calls: list[dict] = []

    async def get_chat_history(self, chat_id, from_message_id=0, offset=0, limit=50):
        self.calls.append({"from": from_message_id, "offset": offset, "limit": limit})
        return self.pages.pop(0) if self.pages else []


def _panel(pages: list[list[dict]], last_message_id: int = 0):
    _app()
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(users={}, chats={100: {"title": "T",
                                                   "last_message": {"id": last_message_id}}},
                             supergroups={}, basic_groups={}, online_counts={})
    msg_svc = _FakeMessages(pages)
    noop = SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False,
                           mark_all_as_read=lambda *_a, **_k: None)
    pending: list = []
    panel = ConversationPanel(
        frame, bus=bus, client=client, chat_svc=noop, msg_svc=msg_svc, secret_svc=noop,
        call_svc=noop, audio_svc=noop, run_async=pending.append, on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    frame.Raise()
    _pump()
    return frame, panel, msg_svc, pending


def _select(panel, row: int) -> None:
    """Move the cursor the way a real selection change does."""
    panel._msg_list.select_row(row)
    panel._msg_list._notify_selection()
    _pump()


def _run_pending(pending: list) -> None:
    for item in pending:
        if inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def test_older_history_is_fetched_a_full_page_before_the_top() -> None:
    older = [_message(i) for i in range(299, 199, -1)]  # TDLib returns newest first
    frame, panel, msg_svc, pending = _panel([older])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(300, 500)])
        _select(panel, 60)
        assert msg_svc.calls == [], "no fetch while the cursor is away from the edge"

        _select(panel, 40)
        queued = [item for item in pending if inspect.iscoroutine(item)]
        assert len(queued) == 1, "arriving within the buffer starts one fetch"
        _run_pending(pending)

        assert msg_svc.calls == [{"from": 300, "offset": 0, "limit": 100}]
        assert int(panel._msg_list._model.messages[0]["id"]) == 200, "a whole page arrives"
    finally:
        frame.Destroy()
        _pump()


def test_the_cursor_does_not_move_when_older_rows_are_inserted() -> None:
    older = [_message(i) for i in range(299, 199, -1)]
    frame, panel, msg_svc, pending = _panel([older])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(300, 500)])
        _select(panel, 40)
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 340

        _run_pending(pending)

        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 340
    finally:
        frame.Destroy()
        _pump()


def test_reaching_the_top_of_history_does_not_start_a_fetch_loop() -> None:
    frame, panel, msg_svc, pending = _panel([[]])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(300, 500)])
        _select(panel, 30)
        _run_pending(pending)
        assert len(msg_svc.calls) == 1
        assert panel._older_exhausted is True

        for row in (29, 20, 5, 0, 1, 0, 30):
            _select(panel, row)
        _run_pending(pending)

        assert len(msg_svc.calls) == 1, f"history was re-requested: {msg_svc.calls}"
    finally:
        frame.Destroy()
        _pump()


def test_newer_history_arrives_as_a_full_page_and_the_cursor_stays() -> None:
    newer = [_message(i) for i in range(300, 500)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=499)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 100)
        assert msg_svc.calls == [], "no fetch while the cursor is away from the edge"

        _select(panel, 160)
        queued = [item for item in pending if inspect.iscoroutine(item)]
        assert len(queued) == 1
        _run_pending(pending)

        assert msg_svc.calls == [{"from": 299, "offset": -99, "limit": 100}]
        ids = [int(m["id"]) for m in panel._msg_list._model.messages]
        assert len(ids) == 400, "the whole page is appended, not a message at a time"
        assert ids[-1] == 499
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 260, "cursor stays put"
    finally:
        frame.Destroy()
        _pump()


def test_successive_downs_after_a_page_need_no_further_fetches() -> None:
    newer = [_message(i) for i in range(300, 500)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=499)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 160)
        _run_pending(pending)
        assert len(msg_svc.calls) == 1

        # Walk thirty rows down through what the page just added.
        for row in range(161, 191):
            _select(panel, row)
        _run_pending(pending)

        assert len(msg_svc.calls) == 1, f"the buffer should cover this walk: {msg_svc.calls}"
    finally:
        frame.Destroy()
        _pump()


def test_a_page_that_adds_nothing_falls_back_to_the_newest_page() -> None:
    newest = [_message(i) for i in range(400, 500)]
    frame, panel, msg_svc, pending = _panel([[], newest], last_message_id=499)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 160)
        _run_pending(pending)

        assert [c["from"] for c in msg_svc.calls] == [299, 0], msg_svc.calls
        ids = [int(m["id"]) for m in panel._msg_list._model.messages]
        assert ids[-1] == 499, "the fallback still moves the window forward"
    finally:
        frame.Destroy()
        _pump()


def test_a_window_that_reaches_the_newest_message_never_asks_again() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=299)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        for row in (160, 170, 190, 199, 150, 199):
            _select(panel, row)
        _run_pending(pending)

        assert msg_svc.calls == [], "the newest message is loaded, nothing to fetch"
    finally:
        frame.Destroy()
        _pump()


def test_a_down_at_the_bottom_says_it_is_loading_once_per_fetch() -> None:
    newer = [_message(i) for i in range(300, 500)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=499)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 160)
        _select(panel, 199)
        assert panel._loading_newer is True

        assert panel._edge_is_waiting(wx.WXK_DOWN) is True
        assert panel._pending_direction == 1
        assert panel._edge_announced is True
        announced = [item for item in pending if inspect.iscoroutine(item)]
        assert announced, "it should be announced"

        _run_pending(pending)

        assert panel._pending_direction == 0
        assert panel._edge_announced is False
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 299, "cursor stayed put"
        assert int(panel._msg_list._model.messages[-1]["id"]) == 499
    finally:
        frame.Destroy()
        _pump()


def test_an_arrow_away_from_the_edge_is_left_alone() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=299)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 150)
        assert panel._edge_is_waiting(wx.WXK_DOWN) is False
        assert panel._pending_direction == 0
        assert panel._edge_announced is False
    finally:
        frame.Destroy()
        _pump()


def test_a_list_too_short_to_scroll_keeps_asking_for_more() -> None:
    # The row-count trigger went quiet here: with three rows on screen there is
    # no scrollbar and no distance to the edge, so nothing ever asked for the
    # next page. This is the dead end in a long chat.
    older = [_message(i) for i in range(99, -1, -1)]
    newer = [_message(i) for i in range(100, 200)]
    frame, panel, msg_svc, pending = _panel([older, newer], last_message_id=199)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 103)])
        _select(panel, 1)
        _run_pending(pending)

        asked = {(call["from"], call["offset"]) for call in msg_svc.calls}
        assert (100, 0) in asked, "it must ask for older messages"
        assert any(call["offset"] < 0 for call in msg_svc.calls), "and for newer ones"
        assert len(panel._msg_list._model.messages) > 3, "the list grows out of the dead end"
    finally:
        frame.Destroy()
        _pump()


def test_a_live_message_is_held_back_while_the_user_is_scrolled_back() -> None:
    from nvgram.core.events import NewMessageReceived

    newer = [_message(i) for i in range(400, 500)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=499)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 20)
        assert panel._at_newest_end() is False

        panel._on_new_message(NewMessageReceived(chat_id=100, message=_message(500)))
        _pump()

        assert [int(m["id"]) for m in panel._msg_list._model.messages][-1] == 299, (
            "the window must not grow under the user"
        )
        assert panel._pending_newer_count == 1
        assert panel._newer_notice.IsShown(), "the notice belongs beside the list"
        assert "1 new message" in panel._newer_notice.GetLabel()
        assert panel._active_action == "", "the header is for connection status, not this"
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 120, "focus untouched"
    finally:
        frame.Destroy()
        _pump()


def test_a_live_message_is_inserted_when_the_user_is_at_the_newest_end() -> None:
    from nvgram.core.events import NewMessageReceived

    frame, panel, msg_svc, pending = _panel([], last_message_id=299)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 300)])
        _select(panel, 199)
        assert panel._at_newest_end() is True

        panel._on_new_message(NewMessageReceived(chat_id=100, message=_message(300)))
        _pump()

        assert [int(m["id"]) for m in panel._msg_list._model.messages][-1] == 300
        assert panel._pending_newer_count == 0
    finally:
        frame.Destroy()
        _pump()
