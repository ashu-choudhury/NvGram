"""A jump moves the list cursor, not only the selection.

wxDataViewCtrl's SetCurrentItem/Select move wx's current row and the GTK
selection but leave GtkTreeView's cursor where it was. A screen reader follows
the cursor, so the jump announced the new row while the cursor stayed behind and
the next arrow key carried on from the old place. Each test therefore presses
the arrow key the user would press next and checks the cursor did not go
backwards.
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
    for _ in range(25):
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
    frame = wx.Frame(None, size=(900, 400))
    bus = EventBus()
    client = SimpleNamespace(
        users={1: {"first_name": "james"}},
        chats={100: {"title": "T", "last_message": {"id": last_message_id}}},
        supergroups={}, basic_groups={}, online_counts={},
    )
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


def _press(panel, code: int) -> None:
    panel._msg_list.SetFocus()
    _pump()
    if wx.Window.FindFocus() is not panel._msg_list:
        pytest.skip("cannot give the message list focus here")
    sim = wx.UIActionSimulator()
    sim.KeyDown(code)
    sim.KeyUp(code)
    _pump()


def _run_pending(pending: list) -> None:
    for item in list(pending):
        if inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def test_end_leaves_the_cursor_on_the_newest_message() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=100)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(90, 101)])
        _select(panel, 0)

        _press(panel, wx.WXK_END)
        assert panel._msg_list.get_selected_index() == 10

        # The next key a screen reader user presses continues from the cursor.
        # With the cursor left behind at row 0 this moved back to row 1.
        _press(panel, wx.WXK_DOWN)
        assert panel._msg_list.get_selected_index() == 10, "the cursor stayed at the top"
    finally:
        frame.Destroy()
        _pump()


def test_end_through_the_newest_page_leaves_the_cursor_at_the_end() -> None:
    frame, panel, msg_svc, pending = _panel(
        [[_message(i) for i in range(90, 101)]], last_message_id=100
    )
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(90, 101)])
        _select(panel, 0)

        _press(panel, wx.WXK_END)
        _run_pending(pending)
        assert panel._msg_list.get_selected_index() == 10

        _press(panel, wx.WXK_DOWN)
        assert panel._msg_list.get_selected_index() == 10, "the cursor stayed at the top"
    finally:
        frame.Destroy()
        _pump()


def test_the_recent_button_leaves_the_cursor_on_the_newest_message() -> None:
    frame, panel, msg_svc, pending = _panel(
        [[_message(i) for i in range(90, 101)]], last_message_id=100
    )
    try:
        panel._older_exhausted = True
        panel._msg_list._model.set_messages([_message(i) for i in range(90, 101)])
        _select(panel, 0)

        panel._on_go_to_most_recent(None)
        _run_pending(pending)

        count = len(panel._msg_list._model.messages)
        assert count > 0
        assert panel._msg_list.get_selected_index() == count - 1
        _press(panel, wx.WXK_DOWN)
        assert panel._msg_list.get_selected_index() == count - 1
    finally:
        frame.Destroy()
        _pump()


def test_home_leaves_the_cursor_on_the_first_message() -> None:
    frame, panel, msg_svc, pending = _panel([], last_message_id=200)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 200)])
        panel._older_exhausted = True
        _select(panel, 50)

        _press(panel, wx.WXK_HOME)
        _run_pending(pending)
        assert panel._msg_list.get_selected_index() == 0

        _press(panel, wx.WXK_UP)
        assert panel._msg_list.get_selected_index() == 0, "the cursor stayed in the middle"
    finally:
        frame.Destroy()
        _pump()
