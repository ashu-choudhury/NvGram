"""Accessible popup-menu helpers tuned for wxGTK3 keyboard navigation."""

from __future__ import annotations

import re

import wx

_INVITE_LINK_RE = re.compile(
    r"(?:https?://)?(?:t\.me|telegram\.me)/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+)|tg://join\?invite=[A-Za-z0-9_-]+",
    re.IGNORECASE,
)


def extract_invite_link(text: str) -> str:
    """Return the first Telegram invite link found in *text*, or empty string."""
    if not text:
        return ""
    match = _INVITE_LINK_RE.search(text)
    return match.group(0) if match else ""


def popup_menu_at(owner: wx.Window, menu: wx.Menu, *, from_button: bool = False) -> None:
    """Open *menu* anchored cleanly so Up/Down arrow keys work on wxGTK3 + Orca.

    Unanchored PopupMenu() on buttons or synchronous calls from EVT_KEY_DOWN can
    fail to acquire keyboard grab on GTK3. Call this via wx.CallAfter when triggered
    from a key-down handler.
    """
    if not owner or owner.IsBeingDeleted():
        menu.Destroy()
        return
    try:
        size = owner.GetSize()
        pos = wx.Point(0, max(0, size.height)) if from_button else wx.Point(16, min(24, max(0, size.height // 2)))
        owner.PopupMenu(menu, pos)
    finally:
        menu.Destroy()
