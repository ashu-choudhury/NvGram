"""The per-chat scroll anchor: stored, restored, and dropped when it goes stale."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from nvgram.ui.scroll_anchor import anchor_entry, anchor_row, is_stale


def _msgs(ids: list[int]) -> list[dict]:
    return [{"id": i} for i in ids]


def test_an_entry_is_read_back_as_message_and_offset() -> None:
    assert anchor_entry({"7": [120, 40]}, 7) == (120, 40)
    assert anchor_entry({"7": [120]}, 7) is None, "an entry without an offset is unusable"
    assert anchor_entry({}, 7) is None
    assert anchor_entry(None, 7) is None


def test_an_anchor_behind_the_read_position_is_stale() -> None:
    assert is_stale(anchor_message_id=100, last_read_message_id=150) is True
    assert is_stale(anchor_message_id=150, last_read_message_id=150) is False
    assert is_stale(anchor_message_id=200, last_read_message_id=150) is False
    assert is_stale(anchor_message_id=100, last_read_message_id=0) is False


def test_the_anchor_is_found_by_message_id_not_by_index() -> None:
    assert anchor_row(_msgs([300, 200, 100]), 200) == 1
    assert anchor_row(_msgs([300, 200, 100]), 999) is None


# --- the panel side, with a real widget ------------------------------------------------

wx = pytest.importorskip("wx")

from nvgram.core.event_bus import EventBus  # noqa: E402
from nvgram.ui.chat_panel import ConversationPanel  # noqa: E402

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
    for _ in range(10):
        wx.Yield()
        time.sleep(0.01)


def _message(mid: int) -> dict:
    return {"id": mid, "sender_id": {"@type": "messageSenderUser", "user_id": 1},
            "content": {"@type": "messageText", "text": {"text": f"m{mid}", "entities": []}}}


def _panel(prefs):
    _app()
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(users={}, chats={100: {"title": "T", "last_read_inbox_message_id": 0}},
                             supergroups={}, basic_groups={}, online_counts={})
    noop = SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False,
                           mark_all_as_read=lambda *_a, **_k: None)
    saved: list[int] = []
    panel = ConversationPanel(
        frame, bus=bus, client=client, chat_svc=noop, msg_svc=noop, secret_svc=noop,
        call_svc=noop, audio_svc=noop, run_async=lambda c: None, on_back=lambda: None,
        preferences=prefs, save_preferences=lambda: saved.append(1),
    )
    panel._chat_id = 100
    frame.Show()
    _pump()
    return frame, panel, saved


def test_the_anchor_is_saved_when_the_user_leaves_a_chat() -> None:
    prefs = SimpleNamespace(chat_anchors={})
    frame, panel, saved = _panel(prefs)
    try:
        panel._msg_list._model.set_messages([_message(i) for i in range(100, 200)])
        panel._msg_list.select_row(42)
        _pump()

        panel._remember_anchor()

        entry = prefs.chat_anchors["100"]
        assert entry[0] == 142, "the message under the cursor"
        assert isinstance(entry[1], int)
        assert saved, "it is written out"
    finally:
        frame.Destroy()
        _pump()


def test_opening_a_chat_puts_the_user_back_on_their_message() -> None:
    prefs = SimpleNamespace(chat_anchors={"100": [150, 0]})
    frame, panel, saved = _panel(prefs)
    try:
        ordered = [_message(i) for i in range(100, 200)]
        panel._msg_list._model.set_messages(ordered)
        assert panel._restore_anchor(100, ordered) is True
        assert int(panel._msg_list.get_selected_raw_message()["id"]) == 150
    finally:
        frame.Destroy()
        _pump()


def test_a_stale_anchor_is_dropped_rather_than_restored() -> None:
    prefs = SimpleNamespace(chat_anchors={"100": [120, 0]})
    frame, panel, saved = _panel(prefs)
    try:
        panel._client.chats[100]["last_read_inbox_message_id"] = 180
        ordered = [_message(i) for i in range(100, 200)]
        panel._msg_list._model.set_messages(ordered)
        assert panel._restore_anchor(100, ordered) is False
        assert "100" not in prefs.chat_anchors, "the stale entry is removed"
        assert saved, "and the removal is written out"
    finally:
        frame.Destroy()
        _pump()
