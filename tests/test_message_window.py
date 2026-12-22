"""End reaches the newest message, and the window knows when it is stale."""

from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest

def _window():
    # Imported inside the tests so the file still collects against code that
    # predates this module, and fails on behaviour rather than at import.
    from nvgram.ui import message_window

    return message_window


def _msgs(ids: list[int]) -> list[dict]:
    return [{"id": i} for i in ids]


def test_newest_loaded_id_ignores_the_separator() -> None:
    newest_loaded_id = _window().newest_loaded_id
    assert newest_loaded_id([{"id": 1}, {"id": 2}, {"id": -1, "@type": "unread_separator"}]) == 2
    assert newest_loaded_id([]) == 0


def test_a_window_opened_at_the_unread_boundary_is_stale() -> None:
    # Chat opened around the last read message: nothing newer than 40 is loaded
    # even though the chat runs to 100.
    assert _window().needs_newest_fetch(_msgs([16, 17, 40]), 100) is True


def test_a_window_that_reaches_the_newest_message_is_current() -> None:
    assert _window().needs_newest_fetch(_msgs([70, 99, 100]), 100) is False


def test_an_unknown_newest_message_does_not_trigger_a_reload() -> None:
    assert _window().needs_newest_fetch(_msgs([1, 2]), 0) is False


# --- the key itself, with a real wx -------------------------------------------------

_APP = None


def _wx():
    """The toolkit, or a skip, but only inside the tests that need it."""
    import sys

    try:
        import wx
    except Exception as err:  # not installed, or no usable GTK behind it
        sys.modules.pop("wx", None)
        pytest.skip(f"wx is not usable here: {err}")
    return wx


def _app():
    global _APP
    wx = _wx()
    if _APP is None:
        try:
            _APP = wx.App(False)
        except Exception as err:
            pytest.skip(f"wx cannot start here: {err}")
    return _APP


def _message(mid: int) -> dict:
    return {
        "id": mid,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": f"message {mid}", "entities": []}},
    }


def _press_end(panel) -> None:
    """A real End key press, delivered by X to the focused list."""
    wx = _wx()
    panel._msg_list.SetFocus()
    _pump()
    if wx.Window.FindFocus() is not panel._msg_list:
        pytest.skip("cannot give the message list focus here")
    sim = wx.UIActionSimulator()
    sim.KeyDown(wx.WXK_END)
    sim.KeyUp(wx.WXK_END)
    _pump()


def _coros(pending: list) -> list:
    return [p for p in pending if inspect.iscoroutine(p)]


def _pump() -> None:
    wx = _wx()
    for _ in range(20):
        wx.Yield()
        time.sleep(0.01)


def _panel(last_message_id: int, history: list[dict]):
    wx = _wx()
    _app()
    frame = wx.Frame(None)
    bus = SimpleNamespace(publish_soon=lambda *_a: None, subscribe_ui=lambda *_a, **_k: (lambda: None))
    client = SimpleNamespace(users={1: {"first_name": "james"}},
                             chats={100: {"title": "T", "last_message": {"id": last_message_id}}},
                             supergroups={}, basic_groups={}, online_counts={})
    calls: list[dict] = []

    async def get_chat_history(chat_id, from_message_id=0, offset=0, limit=50):
        calls.append({"from": from_message_id, "offset": offset, "limit": limit})
        return history

    msg_svc = SimpleNamespace(get_chat_history=get_chat_history)
    noop = SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False,
                           mark_all_as_read=lambda *_a, **_k: None)
    pending: list = []
    panel = __import__("nvgram.ui.chat_panel", fromlist=["ConversationPanel"]).ConversationPanel(
        frame, bus=bus, client=client, chat_svc=noop, msg_svc=msg_svc, secret_svc=noop,
        call_svc=noop, audio_svc=noop, run_async=pending.append, on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    return frame, panel, pending, calls


def test_end_fetches_the_newest_page_when_the_window_is_stale() -> None:
    frame, panel, pending, calls = _panel(100, [_message(i) for i in range(81, 101)])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(1, 21)])
        panel._msg_list.select_row(0)
        _press_end(panel)
        queued = _coros(pending)
        assert queued, "End should have scheduled a fetch of the newest messages"
        asyncio.run(queued[0])
        _pump()

        model = panel._msg_list._model
        assert int(model.messages[-1]["id"]) == 100
        assert panel._msg_list.get_selected_index() == len(model.messages) - 1
        assert calls and calls[0]["from"] == 0, calls
    finally:
        frame.Destroy()
        _pump()


def test_end_only_moves_the_cursor_when_the_window_already_ends_at_the_newest() -> None:
    frame, panel, pending, calls = _panel(100, [])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(90, 101)])
        panel._msg_list.select_row(0)
        _press_end(panel)

        assert _coros(pending) == [], "no fetch is needed when the newest message is loaded"
        assert calls == []
        assert panel._msg_list.get_selected_index() == len(panel._msg_list._model.messages) - 1
        wx = _wx()
        assert wx.Window.FindFocus() is panel._msg_list
    finally:
        frame.Destroy()
        _pump()


def test_end_reloads_the_newest_page_when_the_chat_last_message_is_unknown() -> None:
    # chats[cid]["last_message"] is only filled from chat updates, so a chat
    # opened by id can have no last_message at all. End must still jump.
    frame, panel, pending, calls = _panel(0, [_message(i) for i in range(900, 1000)])
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        _select_first(panel)

        _press_end(panel)

        queued = _coros(pending)
        assert queued, "End must fetch the newest page when it cannot prove the window is current"
        for coro in queued:
            asyncio.run(coro)
        _pump()

        assert int(panel._msg_list._model.messages[-1]["id"]) == 999
        assert panel._msg_list.get_selected_index() == len(panel._msg_list._model.messages) - 1
    finally:
        frame.Destroy()
        _pump()


def _select_first(panel) -> None:
    panel._msg_list.select_row(0)
    panel._msg_list._notify_selection()
    _pump()


def test_a_jump_never_presents_an_unselected_list() -> None:
    # The model reset drops the old selection before the new one exists; letting
    # that through is what makes End announce "nothing selected" mid-jump.
    frame, panel, pending, calls = _panel(100, [_message(i) for i in range(900, 1000)])
    try:
        seen: list[object] = []
        panel._msg_list._on_message_selected = seen.append

        panel._msg_list._model.set_messages([_message(i) for i in range(100, 130)])
        panel._msg_list.set_messages([_message(i) for i in range(900, 1000)])
        _pump()

        assert None not in seen, f"an unselected state was presented: {seen}"
        assert panel._msg_list.get_selected_index() == 99
    finally:
        frame.Destroy()
        _pump()
