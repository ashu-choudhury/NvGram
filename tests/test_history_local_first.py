"""History is read from TDLib's local database first, the network only when short."""

from __future__ import annotations

import asyncio

from nvgram.services.message_service import MessageService


class _Gateway:
    def __init__(self, answers: list[list]) -> None:
        self.answers = answers
        self.requests: list[dict] = []
        self.flags: list[bool] = []

    async def request(self, payload, *, retry_flood_wait: bool = False):
        self.requests.append(dict(payload))
        self.flags.append(retry_flood_wait)
        answer = self.answers.pop(0) if self.answers else []
        return {"messages": answer}


def _history(gateway: _Gateway, limit: int = 3) -> list:
    service = MessageService(gateway)  # type: ignore[arg-type]
    return asyncio.run(service.get_chat_history(7, from_message_id=50, offset=0, limit=limit))


def test_a_local_hit_is_used_and_the_network_is_never_touched() -> None:
    gateway = _Gateway([[{"id": 3}, {"id": 2}, {"id": 1}]])
    result = _history(gateway)

    assert [m["id"] for m in result] == [3, 2, 1]
    assert len(gateway.requests) == 1, "one call only"
    assert gateway.requests[0]["only_local"] is True
    assert gateway.flags == [False], "a local read must not carry the rate-limit retry"


def test_a_local_shortfall_repeats_the_same_request_once_against_the_network() -> None:
    gateway = _Gateway([[{"id": 3}], [{"id": 3}, {"id": 2}, {"id": 1}]])
    result = _history(gateway)

    assert len(result) == 3
    assert len(gateway.requests) == 2, "exactly one network attempt"
    first, second = gateway.requests
    assert first["only_local"] is True and second["only_local"] is False
    for key in ("chat_id", "from_message_id", "offset", "limit"):
        assert first[key] == second[key], f"{key} must be identical in both calls"
    assert gateway.flags == [False, True], "only the network half retries a rate limit"


def test_a_page_the_network_cannot_fill_is_returned_as_is() -> None:
    gateway = _Gateway([[{"id": 3}], [{"id": 3}, {"id": 2}]])
    result = _history(gateway)

    assert [m["id"] for m in result] == [3, 2]
    assert len(gateway.requests) == 2


def test_null_messages_do_not_count_towards_a_full_page() -> None:
    gateway = _Gateway([[{"id": 3}, None, {"id": 2}], [{"id": 3}, {"id": 2}, {"id": 1}]])
    result = _history(gateway)

    assert len(gateway.requests) == 2, "two real messages is short of three"
    assert len(result) == 3


def test_an_empty_local_answer_falls_back_to_the_network() -> None:
    gateway = _Gateway([[], [{"id": 9}]])
    result = _history(gateway, limit=1)

    assert [m["id"] for m in result] == [9]
    assert gateway.requests[1]["only_local"] is False
