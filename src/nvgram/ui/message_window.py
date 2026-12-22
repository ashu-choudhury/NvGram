"""Which part of a chat the loaded message window covers.

The message list only ever extends backwards, so a window opened around the
unread boundary ends well short of the newest message. End has to know whether
the loaded window already reaches the newest message before it moves the cursor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def newest_loaded_id(messages: Sequence[Mapping[str, Any]]) -> int:
    """Id of the newest real message in the window, 0 when there is none."""
    for msg in reversed(messages):
        mid = int(msg.get("id", 0) or 0)
        if mid > 0:
            return mid
    return 0


def needs_newest_fetch(messages: Sequence[Mapping[str, Any]], newest_known_id: int) -> bool:
    """Whether the newest message is still missing from the loaded window.

    ``newest_known_id`` is the chat's last message id as TDLib last reported it;
    0 means it is not known yet, in which case the window is taken as current
    rather than triggering a reload the user did not ask for.
    """
    if newest_known_id <= 0:
        return False
    return newest_loaded_id(messages) < newest_known_id
