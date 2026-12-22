"""Telegram's documented rate-limit error: wait exactly as asked, retry once."""

from __future__ import annotations

import asyncio
import json

import pytest

from nvgram.core.event_bus import EventBus
from nvgram.core.events import RateLimited
from nvgram.core.tdlib_gateway import (
    FLOOD_WAIT_MAX_SECONDS,
    TDLibError,
    TDLibGateway,
)


def _error(wait: int) -> dict:
    return {"@type": "error", "code": 429, "message": f"Too Many Requests: retry after {wait}"}


class _ScriptedTransport:
    """Answers each request with the next scripted response."""

    def __init__(self, gateway: TDLibGateway, responses: list[dict]) -> None:
        self._gateway = gateway
        self._responses = responses
        self.sent: list[dict] = []

    def create_client_id(self) -> int:
        return 1

    def send(self, client_id: int, body: bytes) -> None:
        payload = json.loads(body)
        self.sent.append(payload)
        response = self._responses.pop(0) if self._responses else {"@type": "ok"}
        self._gateway._handle_incoming({**response, "@extra": payload["@extra"]})

    def receive(self, timeout: float):  # pragma: no cover - unused here
        return None

    def execute(self, body: bytes):  # pragma: no cover - unused here
        return None


def _gateway(responses: list[dict]) -> tuple[TDLibGateway, _ScriptedTransport, EventBus]:
    bus = EventBus()
    gateway = TDLibGateway(bus)
    gateway._client_id = 1
    transport = _ScriptedTransport(gateway, responses)
    gateway._transport = transport
    return gateway, transport, bus


def test_the_wait_is_read_from_telegrams_own_error() -> None:
    assert TDLibError(429, "Too Many Requests: retry after 17").flood_wait_seconds == 17
    assert TDLibError(429, "Too Many Requests").flood_wait_seconds is None
    assert TDLibError(400, "Bad Request: retry after 5").flood_wait_seconds is None


def test_a_read_waits_and_retries_once() -> None:
    gateway, transport, bus = _gateway([_error(1), {"@type": "messages", "messages": [1, 2]}])
    seen: list[int] = []
    bus.subscribe(RateLimited, lambda event: seen.append(event.seconds))

    async def run():
        return await gateway.request({"@type": "getChatHistory"}, retry_flood_wait=True)

    result = asyncio.run(run())

    assert result["messages"] == [1, 2]
    assert len(transport.sent) == 2, "one retry, no more"
    assert seen == [1, 0], "the wait is announced and then cleared"


def test_a_second_refusal_is_raised_not_looped() -> None:
    gateway, transport, bus = _gateway([_error(0), _error(0), {"@type": "ok"}])
    seen: list[int] = []
    bus.subscribe(RateLimited, lambda event: seen.append(event.seconds))

    async def run():
        return await gateway.request({"@type": "getChatHistory"}, retry_flood_wait=True)

    with pytest.raises(TDLibError):
        asyncio.run(run())
    assert len(transport.sent) == 2, "it must not keep retrying"
    assert seen[-1] == 0, "the waiting state is cleared even when the retry fails"


def test_a_long_wait_is_surfaced_instead_of_sat_on() -> None:
    gateway, transport, bus = _gateway([_error(FLOOD_WAIT_MAX_SECONDS + 1)])
    seen: list[int] = []
    bus.subscribe(RateLimited, lambda event: seen.append(event.seconds))

    async def run():
        return await gateway.request({"@type": "getChatHistory"}, retry_flood_wait=True)

    with pytest.raises(TDLibError):
        asyncio.run(run())
    assert len(transport.sent) == 1, "no retry for a wait longer than the cap"
    assert seen == [], "nothing is announced for a wait we refuse to sit on"


def test_a_send_is_never_retried() -> None:
    gateway, transport, bus = _gateway([_error(0), {"@type": "message"}])

    async def run():
        return await gateway.request({"@type": "sendMessage"})

    with pytest.raises(TDLibError):
        asyncio.run(run())
    assert len(transport.sent) == 1, "an ambiguous send is surfaced, not repeated"
