"""The message list fetches the next page before the cursor reaches the edge."""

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
    """Records each history request and answers with a fixed page."""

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
    """Move the cursor the way a real selection change does.

    select_row suppresses the widget's own selection event so it can position
    the list without side effects, so the notification is made here.
    """
    panel._msg_list.select_row(row)
    panel._msg_list._notify_selection()
    _pump()


def _run_pending(pending: list) -> None:
    for item in pending:
        if inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def test_the_next_page_is_fetched_ten_rows_before_the_top() -> None:
    older = [_message(i) for i in range(99, 89, -1)]  # TDLib returns newest first
    frame, panel, msg_svc, pending = _panel([older])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 20)
        assert msg_svc.calls == [], "no fetch while the cursor is far from the top"

        _select(panel, 10)

        queued = [item for item in pending if inspect.iscoroutine(item)]
        assert len(queued) == 1, "arriving within the margin starts one fetch"
        _run_pending(pending)
        assert len(msg_svc.calls) == 1
        assert int(panel._msg_list._model.messages[0]["id"]) == 90
    finally:
        frame.Destroy()
        _pump()


def test_the_cursor_does_not_move_when_older_rows_are_inserted() -> None:
    older = [_message(i) for i in range(99, 89, -1)]  # TDLib returns newest first
    frame, panel, msg_svc, pending = _panel([older])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 10)
        selected = panel._msg_list.get_selected_raw_message()
        assert int(selected["id"]) == 110

        _run_pending(pending)

        after = panel._msg_list.get_selected_raw_message()
        assert int(after["id"]) == 110, "the user must stay on the message they were on"
    finally:
        frame.Destroy()
        _pump()


def test_reaching_the_top_of_history_does_not_start_a_fetch_loop() -> None:
    # The page comes back with nothing new, which means the history is exhausted.
    frame, panel, msg_svc, pending = _panel([[]])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 5)
        _run_pending(pending)
        assert len(msg_svc.calls) == 1
        assert panel._older_exhausted is True

        # Arrow around the top of the list: no further requests.
        for row in (4, 3, 2, 1, 0, 1, 2, 0):
            _select(panel, row)
        _run_pending(pending)

        assert len(msg_svc.calls) == 1, f"history was re-requested: {msg_svc.calls}"
    finally:
        frame.Destroy()
        _pump()


def test_the_next_newer_page_is_fetched_before_the_bottom() -> None:
    newer = [_message(i) for i in range(130, 170)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=169)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 15)
        assert msg_svc.calls == [], "no fetch while the cursor is far from the bottom"

        _select(panel, 25)
        queued = [item for item in pending if inspect.iscoroutine(item)]
        assert len(queued) == 1, "arriving within the margin starts one fetch"
        _run_pending(pending)

        assert msg_svc.calls == [{"from": 129, "offset": -40, "limit": 40}]
        assert int(panel._msg_list._model.messages[-1]["id"]) == 169
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 125
    finally:
        frame.Destroy()
        _pump()


def test_a_window_that_reaches_the_newest_message_never_asks_again() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=129)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        for row in (25, 26, 27, 28, 29, 24, 29):
            _select(panel, row)
        _run_pending(pending)

        assert msg_svc.calls == [], "the newest message is loaded, nothing to fetch"
    finally:
        frame.Destroy()
        _pump()


def test_a_down_at_the_bottom_says_it_is_loading_and_then_continues() -> None:
    newer = [_message(i) for i in range(130, 170)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=169)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 25)          # starts the fetch of the newer page
        _select(panel, 29)          # cursor now sits on the last loaded row
        assert panel._loading_newer is True

        key = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        handled = panel._edge_is_waiting(wx.WXK_DOWN)
        assert handled is True, "Down at the bottom must not be silently dropped"
        assert panel._pending_direction == 1
        assert panel._edge_announced is True
        assert any(inspect.iscoroutine(item) for item in pending), "it should be announced"

        _run_pending(pending)

        assert int(panel._msg_list._model.messages[-1]["id"]) == 169
        assert panel._msg_list.get_selected_index() == 30, "the cursor continues one row"
        assert panel._pending_direction == 0
        assert panel._edge_announced is False
    finally:
        frame.Destroy()
        _pump()


def test_an_arrow_away_from_the_edge_is_left_alone() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=129)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select(panel, 15)
        assert panel._edge_is_waiting(wx.WXK_DOWN) is False
        assert panel._pending_direction == 0
        assert panel._edge_announced is False
    finally:
        frame.Destroy()
        _pump()
