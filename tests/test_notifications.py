"""Tests for notification/sound reconnect suppression, rate limiting, and replacement."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from nvgram.core.event_bus import EventBus
from nvgram.core.events import ConnectionStateChanged, NewMessageReceived
from nvgram.core.notifications import NotificationLimiter
from nvgram.media.audio_service import AudioService


class _FakeClock:
    def __init__(self, wall: float = 1_700_000_000.0, mono: float = 100.0) -> None:
        self.wall = wall
        self.mono = mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def get_wall(self) -> float:
        return self.wall

    def get_mono(self) -> float:
        return self.mono


def _msg(msg_id: int, date: float, *, outgoing: bool = False) -> dict[str, Any]:
    return {"id": msg_id, "date": int(date), "is_outgoing": outgoing}


def test_reconnect_after_long_offline_suppresses_backlog_flood() -> None:
    clock = _FakeClock()
    limiter = NotificationLimiter(
        initial_state="connectionStateReady",
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )

    # Normal live message while online works.
    assert limiter.allow(100, _msg(1, clock.wall)) is True

    # Disconnect for 2 hours.
    offline_start = clock.wall
    limiter.on_connection_state("connectionStateWaitingForNetwork")
    clock.advance(7200.0)

    # Messages arriving while offline or catching up are suppressed.
    assert limiter.allow(100, _msg(2, offline_start + 60)) is False
    limiter.on_connection_state("connectionStateUpdating")
    for i in range(20):
        assert limiter.allow(100 + i, _msg(10 + i, offline_start + 120 + i * 30)) is False

    # Reconnect finishes -> grace period suppresses sudden burst of even fresh messages.
    limiter.on_connection_state("connectionStateReady")
    assert limiter.allow(101, _msg(40, clock.wall)) is False
    clock.advance(4.0)
    assert limiter.allow(102, _msg(41, clock.wall)) is False

    # Even after the grace period ends, old backlog messages from offline period are still dropped.
    clock.advance(10.0)
    assert limiter.allow(103, _msg(42, offline_start + 3600)) is False
    assert limiter.allow(104, _msg(43, clock.wall - 180)) is False

    # Fresh live message arriving after reconnect grace window is allowed.
    assert limiter.allow(105, _msg(44, clock.wall)) is True


def test_per_chat_cooldown_and_burst_limit() -> None:
    clock = _FakeClock()
    limiter = NotificationLimiter(
        initial_state="connectionStateReady",
        global_cooldown_s=2.0,
        global_burst_limit=10,
        per_chat_cooldown_s=10.0,
        per_chat_burst_limit=3,
        burst_window_s=60.0,
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )

    # First message in noisy group is allowed.
    assert limiter.allow(500, _msg(1, clock.wall)) is True
    # Rapid follow-ups inside 10s cooldown are suppressed.
    clock.advance(3.0)
    assert limiter.allow(500, _msg(2, clock.wall)) is False
    clock.advance(4.0)
    assert limiter.allow(500, _msg(3, clock.wall)) is False

    # Different chat is not blocked by group 500's per-chat cooldown.
    assert limiter.allow(600, _msg(4, clock.wall)) is True

    # 2nd and 3rd allowed messages in group 500 spaced >=10s apart.
    clock.advance(5.0)  # t=12s since chat 500's 1st
    assert limiter.allow(500, _msg(5, clock.wall)) is True
    clock.advance(12.0)  # t=24s
    assert limiter.allow(500, _msg(6, clock.wall)) is True

    # 4th message in group 500 within 60s window hits per-chat burst limit (3).
    clock.advance(12.0)  # t=36s
    assert limiter.allow(500, _msg(7, clock.wall)) is False

    # Once the 60s window slides past the first message, group 500 can notify again.
    clock.advance(25.0)  # t=61s
    assert limiter.allow(500, _msg(8, clock.wall)) is True


def test_global_cooldown_and_burst_limit_across_chats() -> None:
    clock = _FakeClock()
    limiter = NotificationLimiter(
        initial_state="connectionStateReady",
        global_cooldown_s=2.0,
        global_burst_limit=5,
        per_chat_cooldown_s=10.0,
        per_chat_burst_limit=3,
        burst_window_s=60.0,
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )

    assert limiter.allow(1, _msg(1, clock.wall)) is True
    clock.advance(1.0)
    # Blocked by global 2s cooldown even though it's a different chat.
    assert limiter.allow(2, _msg(2, clock.wall)) is False

    for i in range(2, 6):
        clock.advance(3.0)
        assert limiter.allow(i, _msg(i, clock.wall)) is True

    # 6th distinct chat within 60s hits global burst limit (5).
    clock.advance(3.0)
    assert limiter.allow(99, _msg(99, clock.wall)) is False

    # After the window slides past the 1st notification, another chat is allowed.
    clock.advance(50.0)
    assert limiter.allow(99, _msg(100, clock.wall)) is True


@pytest.mark.asyncio
async def test_audio_service_suppresses_sound_during_sync_and_reconnect() -> None:
    bus = EventBus()

    class _FakeClient:
        def __init__(self) -> None:
            self.connection_state = "connectionStateUpdating"
            self.chats: dict[int, dict[str, Any]] = {100: {"id": 100, "title": "Group"}}

    client = _FakeClient()
    audio = AudioService(bus=bus, earcons_enabled=True, client=client)
    audio._load_sound_pcm = AsyncMock(return_value=b"")  # type: ignore[method-assign]
    audio.play_tone = AsyncMock()  # type: ignore[method-assign]

    now = audio._notif_limiter.started_at + 1.0
    try:
        # While syncing (connectionStateUpdating), incoming message plays no sound.
        await audio._on_new_message(NewMessageReceived(chat_id=100, message=_msg(1, now)))
        assert audio.play_tone.await_count == 0
        assert audio._last_msg_sound_at == 0.0

        # Transition to Ready -> enters reconnect grace period; still suppressed.
        client.connection_state = "connectionStateReady"
        await bus.publish(ConnectionStateChanged(state="connectionStateReady"))
        await audio._on_new_message(NewMessageReceived(chat_id=100, message=_msg(2, now + 1)))
        assert audio.play_tone.await_count == 0

        # After grace period expires, a fresh live message plays once, and immediate repeat is suppressed.
        audio._notif_limiter.suppress_until = 0.0
        await audio._on_new_message(NewMessageReceived(chat_id=100, message=_msg(3, now + 2)))
        assert audio.play_tone.await_count == 1
        assert audio._last_msg_sound_at > 0.0

        await audio._on_new_message(NewMessageReceived(chat_id=100, message=_msg(4, now + 3)))
        assert audio.play_tone.await_count == 1
    finally:
        audio.close()


def test_desktop_notifier_replaces_existing_notification_per_chat() -> None:
    from nvgram.ui.main_frame import _DesktopNotifier

    calls: list[tuple[Any, ...]] = []
    next_id = 10

    class _FakeVariant:
        def __init__(self, sig: str, value: Any) -> None:
            self.sig = sig
            self.value = value

    class _FakeGLib:
        Variant = _FakeVariant

    class _FakeResult:
        def __init__(self, nid: int) -> None:
            self._nid = nid

        def unpack(self) -> tuple[int]:
            return (self._nid,)

    class _FakeProxy:
        def call_sync(self, method: str, params: Any, *_args: Any) -> _FakeResult:
            nonlocal next_id
            assert method == "Notify"
            calls.append(params.value)
            nid = next_id
            next_id += 1
            return _FakeResult(nid)

    notifier = object.__new__(_DesktopNotifier)
    notifier._parent = None
    notifier._on_open_chat = lambda _cid: None
    notifier._proxy = _FakeProxy()
    notifier._glib = _FakeGLib()
    notifier._sig_id = 0
    notifier._notif_chats = {}
    notifier._chat_notif_ids = {}

    notifier.notify("Group A", "msg 1", chat_id=100)
    notifier.notify("Group A", "msg 2", chat_id=100)
    notifier.notify("Group B", "msg 1", chat_id=200)

    # Second notification for chat 100 replaces notification id 10; chat 200 uses 0 (new).
    assert calls[0][1] == 0
    assert calls[1][1] == 10
    assert calls[2][1] == 0
