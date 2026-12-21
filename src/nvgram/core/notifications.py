"""Rate limiting and reconnect catch-up suppression for incoming notifications and sounds."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

_NON_READY_STATES = frozenset(
    {
        "connectionStateWaitingForNetwork",
        "connectionStateConnecting",
        "connectionStateConnectingToProxy",
        "connectionStateUpdating",
    }
)


class NotificationLimiter:
    """Suppresses notification/sound floods during reconnect catch-up and chat bursts."""

    def __init__(
        self,
        *,
        initial_state: str = "",
        global_cooldown_s: float = 2.0,
        global_burst_limit: int = 5,
        per_chat_cooldown_s: float = 10.0,
        per_chat_burst_limit: int = 3,
        burst_window_s: float = 60.0,
        reconnect_grace_s: float = 8.0,
        max_message_age_s: float = 120.0,
        mono_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.global_cooldown_s = global_cooldown_s
        self.global_burst_limit = global_burst_limit
        self.per_chat_cooldown_s = per_chat_cooldown_s
        self.per_chat_burst_limit = per_chat_burst_limit
        self.burst_window_s = burst_window_s
        self.reconnect_grace_s = reconnect_grace_s
        self.max_message_age_s = max_message_age_s
        self._mono = mono_clock
        self._wall = wall_clock

        now_wall = self._wall()
        self.started_at: float = now_wall
        self.min_message_date: float = now_wall - 10.0
        self.connection_state: str = initial_state
        self._was_not_ready: bool = initial_state in _NON_READY_STATES
        self.suppress_until: float = 0.0
        self.last_allowed_at: float = 0.0

        self._global_history: deque[float] = deque()
        self._chat_history: dict[int, deque[float]] = {}

    def on_connection_state(self, state: str) -> None:
        """Track TDLib connection state transitions to suppress backlog bursts on reconnect."""
        self.connection_state = state
        if state == "connectionStateReady":
            if self._was_not_ready:
                self.suppress_until = max(self.suppress_until, self._mono() + self.reconnect_grace_s)
                self.min_message_date = max(self.min_message_date, self._wall() - 10.0)
                self._was_not_ready = False
        elif state in _NON_READY_STATES:
            self._was_not_ready = True

    def _prune_window(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def allow(
        self,
        chat_id: int,
        message: dict[str, Any],
        *,
        connection_state: str | None = None,
    ) -> bool:
        """Return True if this incoming message should trigger a notification or sound."""
        if connection_state is not None and connection_state != self.connection_state:
            self.on_connection_state(connection_state)

        if message.get("is_outgoing", False):
            return False

        # Suppress while offline, connecting, or catching up on missed updates.
        if self.connection_state in _NON_READY_STATES:
            return False

        now_mono = self._mono()
        now_wall = self._wall()

        # Suppress stale/backlog messages (from before startup, before reconnect, or older than max age).
        msg_date = int(message.get("date", 0) or 0)
        if msg_date > 0:
            if msg_date < self.min_message_date:
                return False
            if now_wall - msg_date > self.max_message_age_s:
                return False

        # Suppress during the short grace window right after reconnecting.
        if now_mono < self.suppress_until:
            return False

        cutoff = now_mono - self.burst_window_s

        # Global cooldown and burst limit.
        self._prune_window(self._global_history, cutoff)
        if self.last_allowed_at > 0.0 and now_mono - self.last_allowed_at < self.global_cooldown_s:
            return False
        if len(self._global_history) >= self.global_burst_limit:
            return False

        # Per-chat cooldown and burst limit.
        chat_hist = self._chat_history.get(chat_id)
        if chat_hist is not None:
            self._prune_window(chat_hist, cutoff)
            if chat_hist and now_mono - chat_hist[-1] < self.per_chat_cooldown_s:
                return False
            if len(chat_hist) >= self.per_chat_burst_limit:
                return False
        else:
            if len(self._chat_history) > 256:
                stale = [
                    cid
                    for cid, dq in self._chat_history.items()
                    if not dq or dq[-1] <= cutoff
                ]
                for cid in stale:
                    self._chat_history.pop(cid, None)
            chat_hist = deque()
            self._chat_history[chat_id] = chat_hist

        chat_hist.append(now_mono)
        self._global_history.append(now_mono)
        self.last_allowed_at = now_mono
        return True
