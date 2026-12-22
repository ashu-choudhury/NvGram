"""Version comparison for ``min_nvgram_version``.

Versions are compared numerically component by component, never as strings, so
``2.0.10`` is newer than ``2.0.9``. A trailing pre-release or build suffix
(``2.1.0-beta.1``) is ignored: the numeric prefix is what decides.
"""

from __future__ import annotations

import re

_PART_RE = re.compile(r"^(\d+)")


def parse_version(value: str) -> tuple[int, ...]:
    """Turn ``"2.0.5"`` into ``(2, 0, 5)``. Raises ValueError on nonsense."""
    text = str(value).strip()
    if not text:
        raise ValueError("empty version")
    parts: list[int] = []
    for chunk in text.split("."):
        piece = chunk.strip()
        match = _PART_RE.match(piece)
        if match is None:
            if parts:
                break  # suffix such as "beta" or "rc1" ends the numeric run
            raise ValueError(f"invalid version {value!r}")
        parts.append(int(match.group(1)))
        if piece != match.group(1):
            break  # pre-release or build suffix, for example "0-beta.1"
    if not parts:
        raise ValueError(f"invalid version {value!r}")
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    """Return -1, 0 or 1 as ``left`` is older, equal or newer than ``right``."""
    a = parse_version(left)
    b = parse_version(right)
    width = max(len(a), len(b))
    a = a + (0,) * (width - len(a))
    b = b + (0,) * (width - len(b))
    return (a > b) - (a < b)


def satisfies_minimum(current: str, minimum: str) -> bool:
    """True when ``current`` is at least ``minimum``. An empty minimum always passes."""
    if not str(minimum).strip():
        return True
    return compare_versions(current, minimum) >= 0
