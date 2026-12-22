"""Temporary diagnostics for send attempts.

One record per attempt: the request as it went out, the response or the error,
the error code and message, the time, and whether a retry followed. It is
written to a file he can find so the next real failure leaves a record instead
of a guess.

The message text is never written, only its length and a short hash, so a log
he shares cannot leak his messages.

Turn it off with ``NVGRAM_SEND_DIAGNOSTICS=0``. To remove it entirely, delete
this module and the three calls in ``TDLibGateway.request``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# TDLib requests that put something into a chat.
SEND_TYPES = frozenset(
    {
        "sendMessage",
        "sendMessageAlbum",
        "sendInlineQueryResultMessage",
        "sendBotStartMessage",
        "forwardMessages",
        "resendMessages",
        "addLocalMessage",
    }
)

_OFF = ("0", "false", "no", "off")


def enabled() -> bool:
    """Whether diagnostics are on. On by default; one env var turns it off."""
    return os.environ.get("NVGRAM_SEND_DIAGNOSTICS", "1").strip().lower() not in _OFF


def log_path() -> Path:
    """Where the records go: the user's state directory, in an nvgram folder."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "nvgram" / "send-diagnostics.log"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _summarise(payload: dict[str, Any]) -> dict[str, Any]:
    content = payload.get("input_message_content") or {}
    summary: dict[str, Any] = {
        "request": payload.get("@type"),
        "chat_id": payload.get("chat_id"),
        "content": content.get("@type") if isinstance(content, dict) else None,
        "reply_to": (payload.get("reply_to") or {}).get("message_id"),
    }
    if isinstance(content, dict):
        text = str((content.get("text") or {}).get("text", "") or "")
        if text:
            summary["text_chars"] = len(text)
            summary["text_sha1"] = _sha1(text)
        if content.get("voice_note") or content.get("audio") or content.get("document"):
            summary["media"] = content.get("@type")
    if payload.get("options"):
        summary["options"] = json.dumps(payload.get("options"), sort_keys=True)
    if payload.get("message_ids"):
        summary["message_ids"] = ",".join(str(mid) for mid in payload["message_ids"])
    if payload.get("topic_id"):
        summary["topic_id"] = payload.get("topic_id")
    return summary


def _flat(value: Any) -> str:
    """One line per record, so a grep for an error code finds it."""
    return " ".join(str(value).split())


def _write(record: dict[str, Any]) -> None:
    """Append one record. Never raises: diagnostics must not affect a send."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = " ".join(
            f"{key}={_flat(value)}" for key, value in record.items() if value is not None
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        logger.debug("Could not write send diagnostics", exc_info=True)


def attempt(payload: dict[str, Any], retry_flood_wait: bool) -> dict[str, Any] | None:
    """Record the request being sent. Returns a handle for the outcome."""
    if not enabled() or payload.get("@type") not in SEND_TYPES:
        return None
    record: dict[str, Any] = {
        "at": _now(),
        "event": "attempt",
        **_summarise(payload),
        "retry_allowed": bool(retry_flood_wait),
        "retried": False,
    }
    _write(record)
    return record


def retried(handle: dict[str, Any] | None) -> None:
    """Mark that this request is about to be sent a second time."""
    if handle is not None:
        handle["retried"] = True


def outcome(
    handle: dict[str, Any] | None,
    *,
    result: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> None:
    """Record what came back: the created message, or the error as it arrived."""
    if handle is None:
        return
    record: dict[str, Any] = {
        "at": _now(),
        "event": "outcome",
        "request": handle.get("request"),
        "chat_id": handle.get("chat_id"),
        "retried": handle.get("retried", False),
    }
    if error is not None:
        record["ok"] = False
        record["error"] = type(error).__name__
        record["code"] = getattr(error, "code", None)
        record["message"] = str(error)
    else:
        record["ok"] = True
        if isinstance(result, dict):
            if result.get("id") is not None:
                record["message_id"] = result.get("id")
            if result.get("messages") is not None:
                ids = [m.get("id") for m in result.get("messages") or () if isinstance(m, dict)]
                record["message_ids"] = ",".join(str(mid) for mid in ids)
            if result.get("@type"):
                record["result_type"] = result.get("@type")
    _write(record)
