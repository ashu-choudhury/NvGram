"""The message menu: what it offers, in what order, and how it is reached.

Driven through the real panel: the menu is built by the real handler and
captured at the moment it would be shown, so the labels asserted here are the
ones a screen reader reads.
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
        _APP = wx.App(False)
    return _APP


def _pump() -> None:
    for _ in range(10):
        wx.Yield()
        time.sleep(0.01)


def _message(mid: int = 7, **fields) -> dict:
    msg = {
        "@type": "message",
        "id": mid,
        "chat_id": 100,
        "is_outgoing": False,
        "date": 1700000000,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": "hello", "entities": []}},
    }
    msg.update(fields)
    return msg


class _FakeMessages:
    async def get_chat_history(self, chat_id, from_message_id=0, offset=0, limit=50):
        return []


def _panel(chat: dict | None = None):
    _app()
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        users={1: {"first_name": "james"}},
        chats={100: chat or {"title": "T", "last_message": {"id": 7}}},
        supergroups={}, basic_groups={}, online_counts={},
    )
    noop = SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False,
                           mark_all_as_read=lambda *_a, **_k: None)
    panel = ConversationPanel(
        frame, bus=bus, client=client, chat_svc=noop, msg_svc=_FakeMessages(), secret_svc=noop,
        call_svc=noop, audio_svc=noop, run_async=[].append, on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    _pump()
    return frame, panel


def _menus(panel, msg: dict, monkeypatch) -> dict:
    """Build the menu for *msg* and return its labels, without showing it."""
    captured: dict = {}

    def _capture(menu) -> None:
        top = []
        for item in menu.GetMenuItems():
            sub = item.GetSubMenu()
            top.append(
                {
                    "label": item.GetItemLabel(),
                    "text": item.GetItemLabelText(),
                    "sub": [i.GetItemLabel() for i in sub.GetMenuItems()] if sub else None,
                }
            )
        captured["top"] = top

    monkeypatch.setattr(panel._msg_list, "PopupMenu", _capture)
    monkeypatch.setattr(panel._msg_list, "get_selected_message", lambda: msg)
    panel._on_msg_context_menu(None)
    return captured["top"]


def _texts(items) -> list[str]:
    return [item["text"] for item in items]


def _every_text(items) -> list[str]:
    """Every label in the menu, including the submenus."""
    found: list[str] = []
    for item in items:
        found.append(item["label"])
        found.extend(item["sub"] or [])
    return found


def test_the_menu_offers_read_by_only_when_tdlib_says_it_can(monkeypatch) -> None:
    frame, panel = _panel()
    try:
        without = _menus(panel, _message(can_get_viewers=False), monkeypatch)
        assert not any("Read" in text for text in _every_text(without)), (
            "a chat that cannot list readers must not offer it"
        )

        with_it = _menus(panel, _message(can_get_viewers=True), monkeypatch)
        assert any("Read" in text for text in _every_text(with_it))
    finally:
        frame.Destroy()
        _pump()


def test_the_read_by_item_is_absent_not_disabled(monkeypatch) -> None:
    frame, panel = _panel()
    try:
        items = _menus(panel, _message(can_get_viewers=False), monkeypatch)
        for item in items:
            assert "Read" not in item["text"]
    finally:
        frame.Destroy()
        _pump()


def _mnemonic(label: str) -> str | None:
    """The letter wx would use for the keyboard mnemonic, if there is one."""
    for idx, char in enumerate(label):
        if char == "&" and idx + 1 < len(label) and label[idx + 1] != "&":
            return label[idx + 1].lower()
    return None


def test_the_top_level_is_unigram_style_without_clutter(monkeypatch) -> None:
    frame, panel = _panel()
    try:
        items = _menus(panel, _message(), monkeypatch)
        texts = _texts(items)
        assert texts == [
            "Reply",
            "Reply with Quote...",
            "Pin",
            "Copy text",
            "Copy link",
            "Forward...",
            "React",
            "Select message",
            "Delete",
        ], texts
        lowered = [t.lower() for t in _every_text(items)]
        assert not any("more actions" in t for t in lowered)
        assert not any("remind" in t for t in lowered)
        assert not any("star" in t for t in lowered)
    finally:
        frame.Destroy()
        _pump()


def test_every_entry_has_a_mnemonic_and_none_collide(monkeypatch) -> None:
    frame, panel = _panel()
    try:
        items = _menus(panel, _message(can_get_viewers=True, can_be_edited=True, reply_to={
            "@type": "messageReplyToMessage", "chat_id": 100, "message_id": 3,
        }), monkeypatch)

        def check(labels: list[str], where: str) -> None:
            keys = [_mnemonic(label) for label in labels]
            assert all(keys), f"{where}: an entry has no mnemonic: {labels}"
            duplicates = {key for key in keys if keys.count(key) > 1}
            assert not duplicates, f"{where}: repeated mnemonic {duplicates} in {labels}"

        check([item["label"] for item in items], "top level")
        for item in items:
            if item["sub"]:
                check(item["sub"], item["text"])
    finally:
        frame.Destroy()
        _pump()


def test_the_read_by_label_carries_the_count_once_known(monkeypatch) -> None:
    frame, panel = _panel()
    try:
        panel._viewer_counts[7] = 4
        items = _menus(panel, _message(can_get_viewers=True), monkeypatch)
        assert any("Read by 4" in item["text"] for item in items), _texts(items)

        panel._viewer_counts.clear()
        items = _menus(panel, _message(can_get_viewers=True), monkeypatch)
        assert any("Read by..." in item["text"] for item in items), _texts(items)
    finally:
        frame.Destroy()
        _pump()
