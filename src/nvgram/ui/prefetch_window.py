"""How close the message list is to needing another page, measured in pixels.

Row counts are a poor trigger: a short list cannot scroll at all, so a row-count
rule never asks for more and the list goes quiet at an edge it has already
reached. Distance in pixels is what the user actually feels, and it works when
the list cannot scroll yet.
"""

from __future__ import annotations

# Unigram's base distance before a load, from ChatHistoryView.cs. The threshold
# never exceeds two viewports, so a tall window does not ask absurdly early.
BASE_PREFETCH_PX = 800
MAX_PREFETCH_VIEWPORTS = 2

# Whatever the viewport, never let the buffer drop below this many rows: the
# user should always have a real run of messages either side of the cursor.
MIN_BUFFER_ROWS = 40


def threshold_px(viewport_px: int, row_height: int = 24) -> int:
    viewport = max(1, int(viewport_px))
    by_rows = MIN_BUFFER_ROWS * max(1, int(row_height))
    return max(by_rows, min(BASE_PREFETCH_PX, viewport * MAX_PREFETCH_VIEWPORTS))


def edge_distances(
    *,
    count: int,
    cursor_row: int,
    row_height: int,
    cursor_top: int,
    viewport_px: int,
) -> tuple[int, int]:
    """Pixels of content above and below the viewport, around the cursor.

    ``cursor_top`` is the cursor row's top edge inside the viewport, so the
    content scrolled above the viewport is everything above the cursor minus
    where the cursor sits.
    """
    row_height = max(1, int(row_height))
    above = cursor_row * row_height - cursor_top
    below = (count - 1 - cursor_row) * row_height - (viewport_px - cursor_top - row_height)
    return max(0, above), max(0, below)


def needs_more(
    *,
    count: int,
    cursor_row: int,
    row_height: int,
    cursor_top: int,
    viewport_px: int,
) -> tuple[bool, bool]:
    """(want_older, want_newer) for the current position.

    When the whole list fits in the viewport there is no scrollbar and no
    distance to measure, so both ends are wanted: that is the case a row-count
    trigger misses entirely.
    """
    if count <= 0:
        return True, True
    viewport_px = max(1, int(viewport_px))
    if count * max(1, int(row_height)) <= viewport_px:
        return True, True
    above, below = edge_distances(
        count=count,
        cursor_row=cursor_row,
        row_height=row_height,
        cursor_top=cursor_top,
        viewport_px=viewport_px,
    )
    limit = threshold_px(viewport_px, row_height)
    return above <= limit, below <= limit
