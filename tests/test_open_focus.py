"""Opening a chat puts focus somewhere readable, whatever the chat allows."""

from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from nvgram.core.events import ChatUpdated, MessageSendSucceeded, NewMessageReceived, SpeechAnnounceRequested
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


def _message(mid: int, text: str = "", outgoing: bool = False) -> dict:
    return {
        "@type": "message",
        "id": mid,
        "chat_id": 100,
        "is_outgoing": outgoing,
        "date": 1700000000,
        "sender_id": {"@type": "messageSenderUser", "user_id": 1},
        "content": {"@type": "messageText", "text": {"text": text or f"message {mid}", "entities": []}},
    }


async def _noop_coro():
    return None


class _Bus:
    def __init__(self) -> None:
        self.soon: list = []
        self.published: list = []

    def publish_soon(self, event) -> None:
        self.soon.append(event)

    async def publish(self, event) -> None:
        self.published.append(event)

    def subscribe(self, *_a, **_k):
        return lambda: None

    subscribe_ui = subscribe

    def spoken(self) -> list[str]:
        events = [*self.soon, *self.published]
        return [e.text for e in events if isinstance(e, SpeechAnnounceRequested)]


class _Future:
    """A stand-in for the task the panel would get from its real runner."""

    def __init__(self, coro) -> None:
        self._coro = coro
        self._callbacks: list = []
        self._result = None
        self._error: BaseException | None = None

    def add_done_callback(self, callback) -> None:
        self._callbacks.append(callback)

    def run(self) -> None:
        try:
            self._result = asyncio.run(self._coro)
        except BaseException as err:  # what a real task would hold
            self._error = err
        for callback in self._callbacks:
            callback(self)

    def result(self):
        return self._result

    def exception(self):
        return self._error

    def cancelled(self) -> bool:
        return False


class _FakeMessages:
    def __init__(self, *, sent: dict | None = None, fail: Exception | None = None,
                 history: list[list[dict]] | None = None) -> None:
        self.sent = sent
        self.fail = fail
        self.history = history or []
        self.send_calls: list[dict] = []

    async def get_chat_history(self, chat_id, from_message_id=0, offset=0, limit=50):
        return self.history.pop(0) if self.history else []

    async def parse_markdown_entities(self, text):
        # Stands in for the real parser: **bold** loses its markers.
        if "**" in text:
            return {"text": text.replace("**", ""), "entities": [{"type": "bold"}]}
        return {"text": text, "entities": []}

    async def send_text(self, chat_id, text, **kwargs):
        self.send_calls.append({"chat_id": chat_id, "text": text, **kwargs})
        if self.fail is not None:
            raise self.fail
        return self.sent if self.sent is not None else _message(9001, text, outgoing=True)


def _panel(msg_svc: _FakeMessages, last_message_id: int = 200):
    _app()
    frame = wx.Frame(None, size=(900, 500))
    bus = _Bus()
    client = SimpleNamespace(
        users={1: {"first_name": "james"}},
        chats={100: {"title": "T", "last_message": {"id": last_message_id}}},
        supergroups={}, basic_groups={}, online_counts={}, options={},
    )
    noop = SimpleNamespace(playing_message_id=None, can_start_or_join_call=lambda _c: False,
                           mark_all_as_read=lambda *_a, **_k: None,
                           send_chat_action=lambda *_a, **_k: _noop_coro(),
                           set_chat_draft=lambda *_a, **_k: _noop_coro(),
                           close_chat=lambda *_a, **_k: _noop_coro())
    pending: list = []

    def _queue(coro):
        future = _Future(coro)
        pending.append(future)
        return future

    panel = ConversationPanel(
        frame, bus=bus, client=client, chat_svc=noop, msg_svc=msg_svc, secret_svc=noop,
        call_svc=noop, audio_svc=noop, run_async=_queue, on_back=lambda: None,
    )
    panel._chat_id = 100
    frame.Show()
    frame.Raise()
    _pump()
    return frame, panel, bus, pending


def _run_pending(pending: list) -> None:
    for item in list(pending):
        if isinstance(item, _Future):
            item.run()
        elif inspect.iscoroutine(item):
            asyncio.run(item)
    pending.clear()
    _pump()


def _rows(panel) -> list[dict]:
    return panel._msg_list._model.messages






def _open(panel, chat_id: int = 100) -> None:
    # The harness sets _chat_id already; clear it so the real open path runs.
    panel._chat_id = None
    panel.open_chat(chat_id)
    _pump()


def test_a_read_only_channel_focuses_the_message_list() -> None:
    frame, panel, bus, pending_jobs = _panel(_FakeMessages())
    try:
        # A channel we are only a member of: the composer is shown but disabled.
        panel._client.chats[100] = {
            "title": "News",
            "last_message": {"id": 200},
            "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
            "permissions": {"can_send_basic_messages": True},
        }
        panel._client.supergroups[9] = {
            "is_channel": True,
            "status": {"@type": "chatMemberStatusMember"},
        }
        _open(panel)

        assert not panel._input_ctrl.IsEnabled(), "the composer is disabled here"
        assert wx.Window.FindFocus() is panel._msg_list, "focus landed on the list"
    finally:
        frame.Destroy()
        _pump()


def test_a_restricted_group_focuses_the_message_list() -> None:
    frame, panel, bus, pending_jobs = _panel(_FakeMessages())
    try:
        panel._client.chats[100] = {
            "title": "Group",
            "last_message": {"id": 200},
            "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
            "permissions": {"can_send_basic_messages": True},
        }
        panel._client.supergroups[9] = {
            "is_channel": False,
            "status": {
                "@type": "chatMemberStatusRestricted",
                "permissions": {"can_send_basic_messages": False},
            },
        }
        _open(panel)

        assert not panel._input_ctrl.IsEnabled()
        assert wx.Window.FindFocus() is panel._msg_list
    finally:
        frame.Destroy()
        _pump()


def test_a_chat_we_are_banned_from_focuses_the_message_list() -> None:
    frame, panel, bus, pending_jobs = _panel(_FakeMessages())
    try:
        panel._client.chats[100] = {
            "title": "Group",
            "last_message": {"id": 200},
            "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
            "permissions": {"can_send_basic_messages": True},
        }
        panel._client.supergroups[9] = {
            "is_channel": False,
            "status": {"@type": "chatMemberStatusBanned"},
        }
        _open(panel)

        assert wx.Window.FindFocus() is panel._msg_list
    finally:
        frame.Destroy()
        _pump()


def test_a_writable_chat_still_focuses_the_composer() -> None:
    frame, panel, bus, pending_jobs = _panel(_FakeMessages())
    try:
        panel._client.chats[100] = {
            "title": "Chat",
            "last_message": {"id": 200},
            "type": {"@type": "chatTypePrivate", "user_id": 1},
            "permissions": {"can_send_basic_messages": True},
        }
        _open(panel)

        assert panel._input_ctrl.IsEnabled()
        assert wx.Window.FindFocus() is panel._input_ctrl
    finally:
        frame.Destroy()
        _pump()


def test_the_decision_itself() -> None:
    from nvgram.ui.chat_panel import open_focus_target

    assert open_focus_target(composer_shown=True, composer_enabled=True, join_prompt_shown=False) == "composer"
    assert open_focus_target(composer_shown=True, composer_enabled=False, join_prompt_shown=False) == "messages"
    assert open_focus_target(composer_shown=False, composer_enabled=True, join_prompt_shown=False) == "messages"
    assert open_focus_target(composer_shown=True, composer_enabled=True, join_prompt_shown=True) == "messages"
