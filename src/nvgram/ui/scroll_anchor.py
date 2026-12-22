"""Where the user was standing in a chat, so opening it puts them back.

One entry per chat: the message under the cursor and how far down the viewport
that message sat. Unigram keeps exactly this and nothing else per chat
(SettingsService.cs:344-352, used at DialogViewModel.cs:2773-2797).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def anchor_entry(anchors: Mapping[str, Sequence[int]] | None, chat_id: int) -> tuple[int, int] | None:
    """The stored (message id, offset in pixels) for a chat, or None."""
    if not anchors or not chat_id:
        return None
    entry = anchors.get(str(chat_id))
    if not entry or len(entry) < 2:
        return None
    try:
        return int(entry[0]), int(entry[1])
    except (TypeError, ValueError):
        return None


def is_stale(anchor_message_id: int, last_read_message_id: int) -> bool:
    """Whether the read position has moved past the anchor.

    An anchor behind what has already been read would drop the user back into
    messages they have finished with, so it is dropped instead.
    """
    if anchor_message_id <= 0:
        return True
    if last_read_message_id <= 0:
        return False
    return anchor_message_id < last_read_message_id


def anchor_row(ordered: Sequence[Any], anchor_message_id: int) -> int | None:
    """Index of the anchor message in the loaded window, or None."""
    for idx, message in enumerate(ordered):
        if int(message.get("id", 0) or 0) == anchor_message_id:
            return idx
    return None
