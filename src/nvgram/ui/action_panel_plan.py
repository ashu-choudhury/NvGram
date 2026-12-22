"""Decide how to update the selected-message action bar without destroying focus.

The action bar under the message list used to be torn down and rebuilt from
scratch every time its contents changed. A file's download state is one of
those changes, so activating Download destroyed the button the user was
standing on: keyboard focus was lost and assistive technology saw the object
disappear instead of changing state.

This module holds the decision, free of wx, so it can be tested without a
toolkit: for every slot in the new bar, whether the existing control can be
updated in place or must be replaced, and where focus has to end up.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Items rendered as a hyperlink rather than a button.
LINK_KINDS = frozenset({"jump_reply", "url", "open_forward"})

# The same control changes between these as a file is downloaded and opened.
FILE_ACTION_KINDS = frozenset({"file_download", "file_cancel", "file_open"})

# focus_action values.
FOCUS_NONE = "none"          # nothing had focus, leave focus alone
FOCUS_KEEP = "keep"          # the focused control survives, do not touch focus
FOCUS_RESTORE = "restore"    # the focused item was replaced, focus it again
FOCUS_RESTORE_SLOT = "restore_slot"  # the focused item is gone, its place is not
FOCUS_FALLBACK = "fallback"  # the focused item is gone, focus the message list


def control_class(item: Mapping[str, Any]) -> str:
    """Which kind of control renders this item."""
    return "link" if item.get("kind") in LINK_KINDS else "button"


def item_identity(item: Mapping[str, Any]) -> tuple[str, ...]:
    """What makes two items the same thing to the user, across state changes.

    A file keeps one identity while it goes Download -> Cancel download -> Open,
    so the control can be relabelled instead of replaced. Everything else is
    identified by what activating it would do.
    """
    kind = str(item.get("kind", ""))
    if kind in FILE_ACTION_KINDS:
        return ("file", str(item.get("file_id", "")))
    if kind == "open_forward":
        return (kind, str(item.get("chat_id", "")), str(item.get("user_id", "")))
    if kind == "jump_reply":
        return (kind, str(item.get("chat_id", "")), str(item.get("message_id", "")))
    if kind == "callback":
        return (kind, str(item.get("message_id", "")), str(item.get("value", "")))
    return (kind, str(item.get("value", "")))


def can_reuse(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Whether the control showing ``old`` can show ``new`` in place."""
    return control_class(old) == control_class(new) and item_identity(old) == item_identity(new)


@dataclass(frozen=True)
class Slot:
    """One position in the new bar."""

    index: int
    action: str  # "reuse" or "create"
    item: Mapping[str, Any]


@dataclass(frozen=True)
class ActionPanelPlan:
    """What to do to the action bar to show a new set of items."""

    slots: tuple[Slot, ...]
    drop: tuple[int, ...]  # indexes of old controls that must be destroyed
    focus_action: str
    focus_index: int | None


def plan_action_panel(
    old_items: Sequence[Mapping[str, Any]] | None,
    new_items: Sequence[Mapping[str, Any]] | None,
    focused_index: int | None = None,
    *,
    keep_slot: bool = False,
) -> ActionPanelPlan:
    """Work out the update from the items on screen to the items wanted.

    ``old_items`` are the items the bar currently shows, in order;
    ``focused_index`` is the index in that list whose control has keyboard
    focus, or ``None`` when focus is somewhere else entirely. ``keep_slot``
    says the bar's positions mean something on their own, as in the bot reply
    keyboard: a button whose text changed is a different action, but the user
    is still standing in the same place and focus should stay there.
    """
    old = list(old_items or ())
    new = list(new_items or ())
    reuse = [
        idx < len(old) and can_reuse(old[idx], new[idx]) for idx in range(len(new))
    ]
    drop = tuple(idx for idx in range(len(old)) if idx >= len(new) or not reuse[idx])
    slots = tuple(
        Slot(idx, "reuse" if reuse[idx] else "create", new[idx]) for idx in range(len(new))
    )
    focus_action, focus_index = _focus_plan(old, new, reuse, focused_index, keep_slot)
    return ActionPanelPlan(slots=slots, drop=drop, focus_action=focus_action, focus_index=focus_index)


def _focus_plan(
    old: list[Mapping[str, Any]],
    new: list[Mapping[str, Any]],
    reuse: list[bool],
    focused_index: int | None,
    keep_slot: bool = False,
) -> tuple[str, int | None]:
    if focused_index is None or not (0 <= focused_index < len(old)):
        return FOCUS_NONE, None
    wanted = item_identity(old[focused_index])
    for idx, item in enumerate(new):
        if item_identity(item) != wanted:
            continue
        if idx == focused_index and reuse[idx]:
            # The very control that has focus stays in place.
            return FOCUS_KEEP, idx
        # The same thing is now drawn by another control: focus it once it exists.
        return FOCUS_RESTORE, idx
    if keep_slot and focused_index < len(new):
        return FOCUS_RESTORE_SLOT, focused_index
    # Whatever the user was standing on is no longer on the bar. Never let focus
    # fall through to the composer; the wx layer sends it to the message list.
    return FOCUS_FALLBACK, None
