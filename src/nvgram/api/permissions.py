"""Declared plugin permissions.

Nothing enforces these yet: they are parsed, validated and exposed so an install
screen can show a user what a plugin says it needs. A plugin that declares
nothing gets an empty set, and that is a claim, not a guarantee, because Python
plugins run in-process and can do whatever the user's own permissions allow.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class Permission(StrEnum):
    """Every permission name a manifest may declare."""

    NETWORK = "network"
    FILES = "files"
    CLIPBOARD = "clipboard"
    TELEGRAM_READ = "telegram_read"
    TELEGRAM_WRITE = "telegram_write"
    AUDIO = "audio"
    NOTIFICATIONS = "notifications"
    SECRETS = "secrets"
    SHELL = "shell"
    UI = "ui"


#: One line per permission, for an install screen or a log line.
PERMISSION_DESCRIPTIONS: dict[Permission, str] = {
    Permission.NETWORK: "Talks to the network on its own, beyond Telegram.",
    Permission.FILES: "Reads or writes files outside its own data directory.",
    Permission.CLIPBOARD: "Reads or changes the clipboard.",
    Permission.TELEGRAM_READ: "Reads messages, chats and contacts.",
    Permission.TELEGRAM_WRITE: "Sends, edits or deletes messages and changes chat state.",
    Permission.AUDIO: "Plays or records audio.",
    Permission.NOTIFICATIONS: "Raises notifications or speaks through the screen reader.",
    Permission.SECRETS: "Reads stored credentials.",
    Permission.SHELL: "Runs other programs.",
    Permission.UI: "Adds or changes windows, dialogs and menus.",
}

_VALID = {p.value for p in Permission}


def parse_permissions(raw: Any, *, plugin_id: str = "") -> frozenset[Permission]:
    """Validate a manifest ``permissions`` value.

    Accepts ``None`` or a missing value (no permissions), a single string, or a
    list of strings. Unknown names are rejected, because silently ignoring a
    permission would let a plugin claim less than it uses.
    """
    where = f"Plugin {plugin_id!r}: " if plugin_id else ""
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        names = list(raw)
    else:
        raise ValueError(f"{where}permissions must be a list of strings, got {type(raw).__name__}")

    parsed: set[Permission] = set()
    for name in names:
        if not isinstance(name, str):
            raise ValueError(f"{where}permission {name!r} is not a string")
        key = name.strip().lower()
        if key not in _VALID:
            raise ValueError(
                f"{where}unknown permission {name!r}. Valid permissions: "
                + ", ".join(sorted(_VALID))
            )
        parsed.add(Permission(key))
    return frozenset(parsed)


def describe_permissions(permissions: frozenset[Permission] | set[Permission]) -> list[str]:
    """Return sorted ``name: description`` lines for a set of permissions."""
    return [f"{p.value}: {PERMISSION_DESCRIPTIONS[p]}" for p in sorted(permissions, key=lambda p: p.value)]
