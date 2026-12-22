"""The action-bar update decision: reuse a control instead of destroying it."""

from __future__ import annotations

from nvgram.ui.action_panel_plan import (
    FOCUS_FALLBACK,
    FOCUS_KEEP,
    FOCUS_NONE,
    FOCUS_RESTORE,
    FOCUS_RESTORE_SLOT,
    can_reuse,
    control_class,
    item_identity,
    plan_action_panel,
)


def _file(kind: str, label: str, file_id: int = 42, value: str = "") -> dict:
    return {"kind": kind, "label": label, "value": value, "file_id": file_id}


def _url(url: str) -> dict:
    return {"kind": "url", "label": f"Link: {url}", "value": url}


def test_download_to_cancel_download_reuses_the_control_and_keeps_focus() -> None:
    plan = plan_action_panel(
        [_file("file_download", "Download")],
        [_file("file_cancel", "Cancel download")],
        focused_index=0,
    )
    assert [slot.action for slot in plan.slots] == ["reuse"]
    assert plan.drop == ()
    assert plan.focus_action == FOCUS_KEEP
    assert plan.focus_index == 0


def test_cancel_download_to_open_reuses_the_control_and_keeps_focus() -> None:
    plan = plan_action_panel(
        [_file("file_cancel", "Cancel download")],
        [_file("file_open", "Open", value="/home/u/Downloads/report.pdf")],
        focused_index=0,
    )
    assert [slot.action for slot in plan.slots] == ["reuse"]
    assert plan.focus_action == FOCUS_KEEP


def test_a_different_file_at_the_same_slot_is_recreated() -> None:
    plan = plan_action_panel(
        [_file("file_download", "Download", file_id=1)],
        [_file("file_download", "Download", file_id=2)],
        focused_index=0,
    )
    assert [slot.action for slot in plan.slots] == ["create"]
    assert plan.drop == (0,)
    assert plan.focus_action == FOCUS_FALLBACK


def test_unchanged_items_are_all_reused() -> None:
    items = [_url("https://example.com/a"), _file("file_download", "Download")]
    plan = plan_action_panel(items, [dict(i) for i in items], focused_index=1)
    assert [slot.action for slot in plan.slots] == ["reuse", "reuse"]
    assert plan.drop == ()
    assert plan.focus_action == FOCUS_KEEP


def test_a_changed_url_is_recreated_but_the_file_control_survives() -> None:
    plan = plan_action_panel(
        [_url("https://example.com/a"), _file("file_download", "Download")],
        [_url("https://example.com/b"), _file("file_cancel", "Cancel download")],
        focused_index=1,
    )
    assert [slot.action for slot in plan.slots] == ["create", "reuse"]
    assert plan.drop == (0,)
    assert plan.focus_action == FOCUS_KEEP


def test_an_item_inserted_before_the_focused_one_restores_focus_by_identity() -> None:
    plan = plan_action_panel(
        [_file("file_download", "Download")],
        [_url("https://example.com/a"), _file("file_cancel", "Cancel download")],
        focused_index=0,
    )
    assert [slot.action for slot in plan.slots] == ["create", "create"]
    assert plan.drop == (0,)
    assert plan.focus_action == FOCUS_RESTORE
    assert plan.focus_index == 1


def test_focused_item_that_disappears_falls_back_never_to_the_composer() -> None:
    plan = plan_action_panel(
        [_file("file_download", "Download")],
        [],
        focused_index=0,
    )
    assert plan.slots == ()
    assert plan.drop == (0,)
    assert plan.focus_action == FOCUS_FALLBACK


def test_a_button_replaced_by_a_link_is_recreated() -> None:
    plan = plan_action_panel(
        [{"kind": "callback", "label": "Yes", "value": "a", "message_id": 7}],
        [_url("https://example.com/a")],
        focused_index=0,
    )
    assert [slot.action for slot in plan.slots] == ["create"]
    assert plan.focus_action == FOCUS_FALLBACK


def test_two_inline_buttons_with_the_same_message_differ_by_payload() -> None:
    yes = {"kind": "callback", "label": "Yes", "value": "a", "message_id": 7}
    no = {"kind": "callback", "label": "No", "value": "b", "message_id": 7}
    assert item_identity(yes) != item_identity(no)
    assert not can_reuse(yes, no)


def test_focus_elsewhere_is_left_alone() -> None:
    plan = plan_action_panel(
        [_file("file_download", "Download")],
        [_file("file_cancel", "Cancel download")],
        focused_index=None,
    )
    assert plan.focus_action == FOCUS_NONE


def test_an_empty_bar_creates_everything() -> None:
    plan = plan_action_panel([], [_url("https://example.com/a"), _file("file_download", "Download")])
    assert [slot.action for slot in plan.slots] == ["create", "create"]
    assert plan.drop == ()
    assert plan.focus_action == FOCUS_NONE


def test_control_class_follows_the_item_kind() -> None:
    assert control_class(_url("https://example.com/a")) == "link"
    assert control_class({"kind": "jump_reply", "label": "x", "value": ""}) == "link"
    assert control_class(_file("file_download", "Download")) == "button"
    assert control_class({"kind": "callback", "label": "Yes", "value": "a"}) == "button"


def test_a_grid_button_that_changed_text_keeps_the_users_place() -> None:
    # The bot reply keyboard: the text is the action, so a changed label is a new
    # button, but the user is still standing in the same slot.
    plan = plan_action_panel(
        [{"kind": "quick_text", "label": "Yes", "value": "Yes"}],
        [{"kind": "quick_text", "label": "Sure", "value": "Sure"}],
        focused_index=0,
        keep_slot=True,
    )
    assert [slot.action for slot in plan.slots] == ["create"]
    assert plan.focus_action == FOCUS_RESTORE_SLOT
    assert plan.focus_index == 0


def test_a_vanished_item_still_falls_back_when_the_bar_is_empty() -> None:
    plan = plan_action_panel(
        [{"kind": "quick_text", "label": "Yes", "value": "Yes"}],
        [],
        focused_index=0,
        keep_slot=True,
    )
    assert plan.focus_action == FOCUS_FALLBACK
