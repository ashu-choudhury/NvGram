"""Home, Page Up and Page Down on the real message list.

Real key presses delivered by X to the focused list, not handler calls.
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
    panel._msg_list.select_row(row)
    panel._msg_list._notify_selection()
    _pump()


def _run_pending(pending: list) -> None:
    for item in list(pending):
        if inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def _press(panel, code: int) -> None:
    panel._msg_list.SetFocus()
    _pump()
    if wx.Window.FindFocus() is not panel._msg_list:
        pytest.skip("cannot give the message list focus here")
    sim = wx.UIActionSimulator()
    sim.KeyDown(code)
    sim.KeyUp(code)
    _pump()


def test_home_moves_within_the_window_when_the_start_is_already_loaded() -> None:
    frame, panel, msg_svc, pending = _panel([])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 200)])
        panel._older_exhausted = True
        _select(panel, 50)

        _press(panel, wx.WXK_HOME)
        _run_pending(pending)

        assert panel._msg_list.get_selected_index() == 0
        assert msg_svc.calls == [], "no fetch when the beginning is already loaded"
    finally:
        frame.Destroy()
        _pump()


def test_page_down_moves_a_hundred_messages() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=999)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 400)])
        _select(panel, 50)

        _press(panel, wx.WXK_PAGEDOWN)
        assert panel._msg_list.get_selected_index() == 150
        assert msg_svc.calls == []

        _press(panel, wx.WXK_PAGEUP)
        assert panel._msg_list.get_selected_index() == 50
    finally:
        frame.Destroy()
        _pump()


def test_page_down_at_the_bottom_fetches_and_then_moves() -> None:
    newer = [_message(i) for i in range(400, 600)]
    frame, panel, msg_svc, pending = _panel([newer], last_message_id=599)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 400)])
        _select(panel, 290)

        _press(panel, wx.WXK_PAGEDOWN)
        _run_pending(pending)

        assert msg_svc.calls, "it must fetch what the page needs"
        assert len(panel._msg_list._model.messages) == 500
        assert panel._msg_list.get_selected_index() == 390, "a hundred rows from 290"
    finally:
        frame.Destroy()
        _pump()


def test_page_up_at_the_top_fetches_and_then_moves() -> None:
    older = [_message(i) for i in range(99, 0, -1)]
    frame, panel, msg_svc, pending = _panel([older])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 400)])
        _select(panel, 50)

        _press(panel, wx.WXK_PAGEUP)
        _run_pending(pending)

        assert msg_svc.calls
        assert int(panel._msg_list._model.messages[0]["id"]) == 1
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 50, "a hundred back"
    finally:
        frame.Destroy()
        _pump()


def test_scrolling_is_skipped_when_the_list_has_nothing_to_scroll() -> None:
    # Asking a DataViewCtrl to scroll before its tree exists trips GTK's
    # gtk_tree_view_scroll_to_cell assertion, so the call is guarded.
    frame, panel, msg_svc, pending = _panel([], last_message_id=0)
    try:
        panel._msg_list._model.set_messages([])
        panel._msg_list.ensure_visible_row(0)      # empty model
        panel._msg_list.ensure_visible_row(-1)     # nonsense row
        panel._msg_list.ensure_visible_row(10**6)  # past the end
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 110)])
        panel._msg_list.Hide()
        _pump()
        panel._msg_list.ensure_visible_row(3)      # rows exist, list is hidden
    finally:
        frame.Destroy()
        _pump()


def test_home_moves_the_cursor_before_the_older_pages_arrive() -> None:
    pages = [[_message(i) for i in range(199, 99, -1)], []]
    frame, panel, msg_svc, pending = _panel(pages)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(200, 400)])
        _select(panel, 150)

        _press(panel, wx.WXK_HOME)
        _pump()

        # The pages have not been run yet, but the cursor has already moved.
        assert panel._msg_list.get_selected_index() == 0
        queued = [item for item in pending if inspect.iscoroutine(item)]
        assert queued, "the rest of the history is still being fetched behind it"

        _run_pending(pending)
        assert int(panel._msg_list._model.messages[0]["id"]) == 100
        assert panel._msg_list.get_selected_index() == 0
    finally:
        frame.Destroy()
        _pump()


def test_home_uses_the_beginning_of_the_chat_in_one_request() -> None:
    # Message ids start at 1, so history from id 1 is the start of the chat.
    first_page = [_message(i) for i in range(1, 101)]
    frame, panel, msg_svc, pending = _panel([first_page])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(500, 600)])
        _select(panel, 50)

        _press(panel, wx.WXK_HOME)
        _run_pending(pending)

        assert msg_svc.calls[0]["from"] == 1, "the fast path asks from id 1"
        assert msg_svc.calls[0]["offset"] == -99, "message 1 plus the page after it"
        assert len(msg_svc.calls) == 1, "one request, not a walk"
        assert int(panel._msg_list._model.messages[0]["id"]) == 1
        assert panel._msg_list.get_selected_index() == 0
    finally:
        frame.Destroy()
        _pump()


def test_home_tries_offset_zero_before_walking() -> None:
    pages = [[], [_message(i) for i in range(1, 101)]]
    frame, panel, msg_svc, pending = _panel(pages)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(500, 600)])
        _select(panel, 50)

        _press(panel, wx.WXK_HOME)
        _run_pending(pending)

        assert [call["offset"] for call in msg_svc.calls] == [-99, 0]
        assert len(msg_svc.calls) == 2, "the second anchor answered, so no walk"
        assert int(panel._msg_list._model.messages[0]["id"]) == 1
    finally:
        frame.Destroy()
        _pump()


def test_home_falls_back_to_the_walk_when_both_anchors_return_nothing() -> None:
    pages = [[], [], [_message(i) for i in range(400, 500)], []]
    frame, panel, msg_svc, pending = _panel(pages)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(500, 600)])
        _select(panel, 50)

        _press(panel, wx.WXK_HOME)
        _run_pending(pending)

        assert [call["from"] for call in msg_svc.calls[:2]] == [1, 1], "both anchors first"
        assert len(msg_svc.calls) > 2, "then it walks back"
        assert int(panel._msg_list._model.messages[0]["id"]) == 400
    finally:
        frame.Destroy()
        _pump()
