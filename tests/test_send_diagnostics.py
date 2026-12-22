"""Every send attempt leaves a record: request, outcome, error, retry."""

from __future__ import annotations

import asyncio

from nvgram.core import send_diagnostics
from nvgram.core.tdlib_gateway import TDLibError, TDLibGateway


def _payload(text: str = "hello there") -> dict:
    return {
        "@type": "sendMessage",
        "chat_id": 5,
        "input_message_content": {
            "@type": "inputMessageText",
            "text": {"@type": "formattedText", "text": text},
        },
    }


def _log(tmp_path) -> str:
    path = tmp_path / "nvgram" / "send-diagnostics.log"
    return path.read_text() if path.exists() else ""


def test_a_send_writes_the_request_and_the_outcome(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    gateway = TDLibGateway.__new__(TDLibGateway)

    async def _fake_request(payload, retry_flood_wait, diag=None):
        return {"@type": "message", "id": 77}

    gateway._request_with_flood_wait = _fake_request
    result = asyncio.run(gateway.request(_payload()))

    assert result["id"] == 77
    log = _log(tmp_path)
    assert "event=attempt" in log and "request=sendMessage" in log
    assert "event=outcome" in log and "message_id=77" in log
    assert "ok=True" in log
    assert "retried=False" in log, "a send is never retried"


def test_the_message_text_is_not_written(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    handle = send_diagnostics.attempt(_payload("my private words"), False)
    send_diagnostics.outcome(handle, result={"@type": "message", "id": 1})

    log = _log(tmp_path)
    assert "private" not in log, "the log holds a fingerprint, not his messages"
    assert "text_chars=16" in log


def test_a_rate_limited_send_records_the_code_and_the_message(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    gateway = TDLibGateway.__new__(TDLibGateway)

    async def _failing(payload, retry_flood_wait, diag=None):
        raise TDLibError(429, "Too Many Requests: retry after 12")

    gateway._request_with_flood_wait = _failing
    try:
        asyncio.run(gateway.request(_payload()))
    except TDLibError:
        pass
    else:  # pragma: no cover - the error must reach the caller unchanged
        raise AssertionError("the send error was swallowed")

    log = _log(tmp_path)
    assert "ok=False" in log
    assert "code=429" in log
    assert "retry after 12" in log


def test_a_read_is_not_logged(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    gateway = TDLibGateway.__new__(TDLibGateway)

    async def _fake_request(payload, retry_flood_wait, diag=None):
        return {"messages": []}

    gateway._request_with_flood_wait = _fake_request
    asyncio.run(gateway.request({"@type": "getChatHistory", "chat_id": 5}))

    assert _log(tmp_path) == "", "only sends are recorded"


def test_diagnostics_can_be_turned_off(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("NVGRAM_SEND_DIAGNOSTICS", "0")
    handle = send_diagnostics.attempt(_payload(), False)
    assert handle is None
    assert _log(tmp_path) == ""
