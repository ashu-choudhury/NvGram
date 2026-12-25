"""A failure reaches the interface as a sentence, never as a TDLib object."""

from __future__ import annotations

from nvgram.core import user_message
from nvgram.core.tdlib_gateway import TDLibError


def test_a_too_big_chat_is_explained_in_plain_words() -> None:
    err = TDLibError(400, "Chat is too big")
    text = user_message.plain(err)
    assert text == user_message.TOO_LARGE
    assert "400" not in text and "TDLib" not in text


def test_a_rate_limit_says_to_wait() -> None:
    assert user_message.plain(TDLibError(429, "Too Many Requests: retry after 12")) == user_message.RATE_LIMITED


def test_a_permission_failure_says_so() -> None:
    assert user_message.plain(TDLibError(400, "Chat_write_forbidden")) == user_message.NO_PERMISSION
    assert user_message.plain(TDLibError(403, "Forbidden")) == user_message.NO_PERMISSION


def test_a_missing_message_is_reported_as_gone() -> None:
    assert user_message.plain(TDLibError(400, "Message not found")) == user_message.GONE


def test_a_connection_failure_is_reported_as_no_answer() -> None:
    assert user_message.plain(RuntimeError("Connection timed out")) == user_message.NO_ANSWER


def test_an_unknown_failure_is_generic_and_never_leaks_the_text() -> None:
    text = user_message.plain(RuntimeError("some internal invariant broke"))
    assert text == user_message.GENERIC
    assert "invariant" not in text


def test_a_plain_string_works_too() -> None:
    assert user_message.plain("Chat is too big") == user_message.TOO_LARGE


def test_the_raw_error_is_logged(caplog) -> None:
    with caplog.at_level("WARNING"):
        user_message.plain(TDLibError(400, "Chat is too big"))
    assert any("Chat is too big" in record.getMessage() or "Chat is too big" in str(record.exc_info)
               for record in caplog.records)


def test_message_too_long_and_caption_too_long_are_explained() -> None:
    assert user_message.plain(TDLibError(400, "Message is too long")) == user_message.MESSAGE_TOO_LONG
    assert user_message.plain("MESSAGE_TOO_LONG") == user_message.MESSAGE_TOO_LONG
    assert user_message.plain(TDLibError(400, "Media caption is too long")) == user_message.CAPTION_TOO_LONG
