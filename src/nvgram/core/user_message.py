"""Plain words for a failure, with the technical detail kept for the log.

Every handler used to interpolate the exception into the sentence, and TDLib's
own error object prints itself as "TDLib error 400: Chat is too big", so the
interface showed him protocol detail he cannot act on. One place decides the
sentence; the exception, its code and its traceback go to the log, where they
are useful.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

TOO_LARGE = "This chat is too large for read receipts."
RATE_LIMITED = "Telegram asked us to wait. Try again in a moment."
NO_PERMISSION = "You do not have permission to do that here."
GONE = "That is no longer available."
NO_ANSWER = "Telegram did not answer. Check the connection and try again."
MESSAGE_TOO_LONG = "This message is too long for Telegram (4,096 character limit). Shorten it or split it into smaller parts."
CAPTION_TOO_LONG = "This caption is too long for Telegram. Shorten it and try again."
GENERIC = "That did not work. Try again."


def plain(exc: object, *, fallback: str = GENERIC) -> str:
    """A sentence he can act on, from whatever was raised.

    The raw text is logged here, once, so a call site only has to hand over the
    exception: the code and the TDLib message stay in the log rather than in the
    interface.
    """
    text = "" if exc is None else str(exc)
    code = getattr(exc, "code", None)
    low = text.lower()
    logger.warning("Operation failed: %s", exc, exc_info=exc if isinstance(exc, BaseException) else None)

    # getMessageViewers is the only call that answers this way: TDLib refuses it
    # for a chat too large to list readers.
    if "too big" in low or "chat_too_big" in low or "too large" in low:
        return TOO_LARGE
    if code == 429 or "flood_wait" in low or "too many requests" in low or "retry after" in low:
        return RATE_LIMITED
    if code in (401, 403) or "not enough rights" in low or "forbidden" in low or "not a member" in low:
        return NO_PERMISSION
    if code == 404 or "not found" in low:
        return GONE
    if "caption" in low and "too long" in low:
        return CAPTION_TOO_LONG
    if "message_too_long" in low or "message is too long" in low or "too long" in low:
        return MESSAGE_TOO_LONG
    if "timeout" in low or "timed out" in low or "connection" in low or "network" in low:
        return NO_ANSWER
    return fallback
