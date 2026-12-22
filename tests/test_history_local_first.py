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
    page = [{"id": i} for i in range(50, 44, -1)]  # six messages
    gateway = _Gateway([page])
    result = _history(gateway, limit=6)

    assert [m["id"] for m in result] == [50, 49, 48, 47, 46, 45]
    assert len(gateway.requests) == 1, "one call only"
    assert gateway.requests[0]["only_local"] is True
    assert gateway.flags == [False], "a local read must not carry the rate-limit retry"


def test_a_local_shortfall_repeats_the_same_request_once_against_the_network() -> None:
    local = [{"id": i} for i in range(50, 44, -1)]  # six, enough not to be a short run
    network = [{"id": i} for i in range(50, 40, -1)]  # ten
    gateway = _Gateway([local, network])
    result = _history(gateway, limit=10)

    assert len(result) == 10
    assert len(gateway.requests) == 2, "exactly one network attempt"
    first, second = gateway.requests
    assert first["only_local"] is True and second["only_local"] is False
    for key in ("chat_id", "from_message_id", "offset", "limit"):
        assert first[key] == second[key], f"{key} must be identical in both calls"
    assert gateway.flags == [False, True], "only the network half retries a rate limit"


def test_a_page_the_network_cannot_fill_is_returned_as_is() -> None:
    local = [{"id": i} for i in range(50, 44, -1)]
    network = [{"id": i} for i in range(50, 42, -1)]  # eight, still short of ten
    gateway = _Gateway([local, network])
    result = _history(gateway, limit=10)

    assert len(result) == 8
    assert len(gateway.requests) == 2


def test_null_messages_do_not_count_towards_a_full_page() -> None:
    local = [{"id": 50}, None, {"id": 49}, {"id": 48}, {"id": 47}, {"id": 46}]
    network = [{"id": i} for i in range(50, 40, -1)]
    gateway = _Gateway([local, network])
    result = _history(gateway, limit=10)

    assert [call["only_local"] for call in gateway.requests] == [True, False]
    assert len(result) == 10


def test_an_empty_local_answer_falls_back_to_the_network() -> None:
    gateway = _Gateway([[], [{"id": 9}]])
    result = _history(gateway, limit=1)

    assert [m["id"] for m in result] == [9]
    assert gateway.requests[1]["only_local"] is False


def test_a_very_short_local_answer_is_asked_again_from_the_oldest_message() -> None:
    # TDLib can hand back the same in-memory run twice; asking from the oldest
    # id returned pulls the rest of what is on disk.
    short = [{"id": 30}, {"id": 29}, {"id": 28}]
    rest = [{"id": 28}, {"id": 27}, {"id": 26}, {"id": 25}]
    gateway = _Gateway([short, rest])
    result = _history(gateway, limit=4)

    assert len(gateway.requests) == 2, "no network call: the local retry filled the page"
    retry = gateway.requests[1]
    assert retry["only_local"] is True
    assert retry["from_message_id"] == 28, "it continues from the oldest message returned"
    assert retry["offset"] == 0
    assert [m["id"] for m in result] == [30, 29, 28, 27, 26, 25]


def test_a_local_retry_that_repeats_itself_still_falls_through_to_the_network() -> None:
    short = [{"id": 30}, {"id": 29}]
    gateway = _Gateway([short, short, [{"id": 30}, {"id": 29}, {"id": 28}, {"id": 27}]])
    result = _history(gateway, limit=4)

    assert [call["only_local"] for call in gateway.requests] == [True, True, False]
    assert len(result) == 4


def test_a_local_answer_of_five_is_not_retried_locally() -> None:
    five = [{"id": i} for i in range(30, 25, -1)]
    six = [{"id": i} for i in range(30, 24, -1)]
    gateway = _Gateway([five, six])
    result = _history(gateway, limit=6)

    assert [call["only_local"] for call in gateway.requests] == [True, False]
    assert len(result) == 6
