"""Prefetch is measured in pixels, and fires when the list cannot scroll."""

from __future__ import annotations

from nvgram.ui.prefetch_window import (
    BASE_PREFETCH_PX,
    MIN_BUFFER_ROWS,
    edge_distances,
    needs_more,
    threshold_px,
)


def test_the_threshold_never_drops_below_a_real_buffer_of_rows() -> None:
    assert threshold_px(200, 24) == MIN_BUFFER_ROWS * 24, "a short viewport still keeps 40 rows"
    assert threshold_px(1000, 24) == MIN_BUFFER_ROWS * 24, "40 rows beats the base distance"


def test_the_threshold_never_exceeds_two_viewports() -> None:
    # Two viewports is the ceiling, and the base distance applies under it.
    assert threshold_px(300, 10) == 2 * 300
    assert threshold_px(1000, 10) == BASE_PREFETCH_PX
    assert threshold_px(4000, 24) == MIN_BUFFER_ROWS * 24


def test_a_list_that_cannot_scroll_wants_both_ends() -> None:
    # Three rows in a 600px viewport: no scrollbar, so no distance to measure.
    assert needs_more(count=3, cursor_row=1, row_height=24, cursor_top=24, viewport_px=600) == (
        True,
        True,
    )


def test_the_cursor_far_from_both_ends_wants_nothing() -> None:
    want_older, want_newer = needs_more(
        count=400, cursor_row=200, row_height=24, cursor_top=100, viewport_px=600
    )
    assert (want_older, want_newer) == (False, False)


def test_the_cursor_near_the_top_wants_older_only() -> None:
    want_older, want_newer = needs_more(
        count=400, cursor_row=3, row_height=24, cursor_top=40, viewport_px=600
    )
    assert want_older is True
    assert want_newer is False


def test_the_cursor_near_the_bottom_wants_newer_only() -> None:
    # Row 398 of 400, sitting near the bottom of the viewport.
    want_older, want_newer = needs_more(
        count=400, cursor_row=398, row_height=24, cursor_top=400, viewport_px=600
    )
    assert want_older is False
    assert want_newer is True


def test_distances_are_measured_from_the_viewport_not_the_cursor() -> None:
    above, below = edge_distances(
        count=100, cursor_row=50, row_height=20, cursor_top=100, viewport_px=600
    )
    assert above == 50 * 20 - 100
    assert below == (100 - 1 - 50) * 20 - (600 - 100 - 20)


def test_an_empty_list_wants_both_ends() -> None:
    assert needs_more(count=0, cursor_row=-1, row_height=24, cursor_top=0, viewport_px=600) == (
        True,
        True,
    )
