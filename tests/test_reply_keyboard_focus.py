"""The bot reply keyboard keeps the user's focus when its buttons update.

Needs a running wx and a display; skips cleanly where either is missing.
"""

from __future__ import annotations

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


def _markup(*labels: str) -> dict:
    return {
        "@type": "replyMarkupShowKeyboard",
        "rows": [[{"text": lbl} for lbl in labels]],
    }


def _panel() -> tuple[wx.Frame, ConversationPanel]:
    _app()
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(users={}, chats={100: {"title": "T"}},
                             supergroups={}, basic_groups={}, online_counts={})
    sent: list[str] = []
    msg_svc = SimpleNamespace(send_text=lambda _cid, text: sent.append(text))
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
        msg_svc=msg_svc,  # type: ignore[arg-type]
        secret_svc=noop,  # type: ignore[arg-type]
        call_svc=noop,  # type: ignore[arg-type]
        audio_svc=noop,  # type: ignore[arg-type]
        run_async=lambda _coro: None,
        on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    frame.Raise()
    _pump()
    return frame, panel


def test_unchanged_buttons_are_never_destroyed_and_keep_focus() -> None:
    frame, panel = _panel()
    try:
        panel._update_reply_keyboard(_markup("Yes", "No", "Maybe"))
        _pump()
        buttons = list(panel._reply_kb_ctrls)
        assert [b.GetLabel() for b in buttons] == ["Yes", "No", "Maybe"]
        buttons[1].SetFocus()
        _pump()
        assert wx.Window.FindFocus() is buttons[1]

        # The bot sends the same keyboard again on the next message: nothing on
        # the bar changes, so nothing is touched at all.
        panel._update_reply_keyboard(_markup("Yes", "No", "Maybe"))
        _pump()

        assert panel._reply_kb_ctrls == buttons
        assert wx.Window.FindFocus() is buttons[1]
    finally:
        frame.Destroy()
        _pump()


def test_a_relabelled_button_is_replaced_and_focus_comes_back() -> None:
    frame, panel = _panel()
    try:
        panel._update_reply_keyboard(_markup("Yes", "No"))
        _pump()
        buttons = list(panel._reply_kb_ctrls)
        buttons[0].SetFocus()
        _pump()
        assert wx.Window.FindFocus() is buttons[0]

        panel._update_reply_keyboard(_markup("Sure", "No"))
        _pump()

        new_buttons = panel._reply_kb_ctrls
        assert len(new_buttons) == 2
        assert new_buttons[0].GetLabel() == "Sure"
        assert new_buttons[0].GetName() == "Sure"
        assert new_buttons[1] is buttons[1], "the unchanged button must survive"
        assert wx.Window.FindFocus() is new_buttons[0]
    finally:
        frame.Destroy()
        _pump()


def test_a_withdrawn_keyboard_hands_focus_to_the_message_list() -> None:
    frame, panel = _panel()
    try:
        panel._update_reply_keyboard(_markup("Yes", "No"))
        _pump()
        panel._reply_kb_ctrls[0].SetFocus()
        _pump()

        panel._update_reply_keyboard(None)
        _pump()

        assert panel._reply_kb_ctrls == []
        assert not panel._reply_kb_panel.IsShown()
        focus = wx.Window.FindFocus()
        assert focus is panel._msg_list
        assert focus is not panel._input_ctrl
    finally:
        frame.Destroy()
        _pump()


def test_an_identical_keyboard_is_not_rebuilt_at_all() -> None:
    frame, panel = _panel()
    try:
        panel._update_reply_keyboard(_markup("Yes", "No"))
        _pump()
        before = list(panel._reply_kb_ctrls)

        rebuilt: list[object] = []
        original = panel._create_quick_text_control

        def counting(index, item):
            rebuilt.append(item)
            return original(index, item)

        panel._create_quick_text_control = counting
        panel._update_reply_keyboard(_markup("Yes", "No"))
        _pump()

        assert rebuilt == [], "an unchanged keyboard must not recreate any button"
        assert panel._reply_kb_ctrls == before
    finally:
        frame.Destroy()
        _pump()
