"""Declarative keyboard shortcuts for plugins.

A plugin never grabs a gesture. It declares one or more preferred gestures on a
method, the plugin manager builds a single table across every enabled plugin,
and collisions are reported instead of one plugin silently winning.

    from nvgram.api import Plugin, shortcut

    class MyPlugin(Plugin):
        @shortcut("Ctrl+Alt+M", "Ctrl+Alt+Shift+M", id="announce",
                  description="Speak the current chat name")
        def announce(self) -> None:
            ...

The first gesture is the preference. If another plugin already holds it, the
next one in the list is used and the move is reported as a fallback, so nothing
is stolen and nothing disappears quietly. Rebinding by the user is not built
yet; ``preferred`` is what a rebind screen will offer later.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from nvgram.api.errors import PluginShortcutError

MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")

_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "ctl": "ctrl",
    "alt": "alt",
    "option": "alt",
    "opt": "alt",
    "shift": "shift",
    "win": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "command": "win",
}

_KEY_ALIASES = {
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "enter": "enter",
    "return": "enter",
    "esc": "escape",
    "escape": "escape",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "ins": "insert",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pgup": "pageup",
    "pagedown": "pagedown",
    "pgdn": "pagedown",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "plus": "plus",
    "minus": "minus",
    "comma": "comma",
    "period": "period",
    "slash": "slash",
    "backslash": "backslash",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "grave": "grave",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
    "menu": "menu",
}

_SHORTCUT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def normalize_gesture(gesture: str) -> str:
    """Return the canonical form of a gesture, for example ``ctrl+alt+m``.

    Accepts ``Ctrl+Alt+M``, ``ALT+CTRL+m`` and ``control+option+m`` alike, so a
    comparison between two plugins never depends on spelling.
    """
    if not isinstance(gesture, str) or not gesture.strip():
        raise PluginShortcutError("A shortcut gesture must be a non-empty string")
    parts = [p.strip() for p in gesture.split("+")]
    if any(not p for p in parts):
        raise PluginShortcutError(f"Invalid gesture {gesture!r}: empty part")

    modifiers: list[str] = []
    key = ""
    for part in parts:
        lowered = part.lower()
        if lowered in _MODIFIER_ALIASES:
            mod = _MODIFIER_ALIASES[lowered]
            if mod in modifiers:
                raise PluginShortcutError(f"Invalid gesture {gesture!r}: repeated modifier {mod}")
            modifiers.append(mod)
            continue
        if key:
            raise PluginShortcutError(f"Invalid gesture {gesture!r}: more than one key")
        key = _normalize_key(part, gesture)

    if not key:
        raise PluginShortcutError(f"Invalid gesture {gesture!r}: no key")
    if not any(m in modifiers for m in ("ctrl", "alt", "win")) and not key.startswith("f"):
        raise PluginShortcutError(
            f"Invalid gesture {gesture!r}: a shortcut needs Ctrl, Alt or Win, "
            "or a function key, so it cannot collide with typing"
        )
    ordered = [m for m in MODIFIER_ORDER if m in modifiers]
    return "+".join([*ordered, key])


def _normalize_key(part: str, gesture: str) -> str:
    lowered = part.lower()
    if lowered in _KEY_ALIASES:
        return _KEY_ALIASES[lowered]
    if len(part) == 1 and (part.isalnum()):
        return lowered
    if re.fullmatch(r"f([1-9]|1\d|2[0-4])", lowered):
        return lowered
    raise PluginShortcutError(f"Invalid gesture {gesture!r}: unknown key {part!r}")


@dataclass(slots=True, frozen=True)
class ShortcutSpec:
    """A shortcut as declared by a plugin, before the manager resolves it."""

    plugin_id: str
    shortcut_id: str
    description: str
    preferred: tuple[str, ...]
    attribute: str

    def describe(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "shortcut_id": self.shortcut_id,
            "description": self.description,
            "preferred": list(self.preferred),
            "attribute": self.attribute,
        }


@dataclass(slots=True, frozen=True)
class ShortcutBinding:
    """A shortcut after resolution: which gesture it actually holds and who handles it."""

    plugin_id: str
    shortcut_id: str
    gesture: str
    preferred: tuple[str, ...]
    description: str
    handler: Callable[[], Any] = field(compare=False, repr=False)
    fallback_used: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "shortcut_id": self.shortcut_id,
            "gesture": self.gesture,
            "preferred": list(self.preferred),
            "description": self.description,
            "fallback_used": self.fallback_used,
        }


@dataclass(slots=True, frozen=True)
class ShortcutIssue:
    """A problem or notable decision made while building the table.

    ``kind`` is ``conflict`` (nothing free, shortcut unbound), ``fallback``
    (bound to a lower preference because the first was taken), ``duplicate``
    (two shortcuts with the same id in one plugin) or ``invalid`` (bad
    declaration that did not stop the plugin from loading).
    """

    plugin_id: str
    shortcut_id: str
    kind: str
    gesture: str | None
    detail: str

    def describe(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "shortcut_id": self.shortcut_id,
            "kind": self.kind,
            "gesture": self.gesture,
            "detail": self.detail,
        }


class ShortcutTable:
    """The resolved gesture table for every enabled plugin."""

    def __init__(self, bindings: dict[str, ShortcutBinding] | None = None,
                 issues: list[ShortcutIssue] | None = None) -> None:
        self.bindings: dict[str, ShortcutBinding] = bindings or {}
        self.issues: list[ShortcutIssue] = issues or []

    def __len__(self) -> int:
        return len(self.bindings)

    def __contains__(self, gesture: object) -> bool:
        if not isinstance(gesture, str):
            return False
        try:
            return normalize_gesture(gesture) in self.bindings
        except PluginShortcutError:
            return False

    def resolve(self, gesture: str) -> ShortcutBinding | None:
        """Return the binding for a gesture, or None when nothing is bound."""
        try:
            return self.bindings.get(normalize_gesture(gesture))
        except PluginShortcutError:
            return None

    def dispatch(self, gesture: str) -> bool:
        """Run the handler bound to a gesture. Returns False when nothing is bound."""
        binding = self.resolve(gesture)
        if binding is None:
            return False
        binding.handler()
        return True

    def for_plugin(self, plugin_id: str) -> list[ShortcutBinding]:
        return [b for b in self.bindings.values() if b.plugin_id == plugin_id]

    def conflicts(self) -> list[ShortcutIssue]:
        return [i for i in self.issues if i.kind == "conflict"]

    def describe(self) -> dict[str, Any]:
        return {
            "bindings": [b.describe() for b in self.bindings.values()],
            "issues": [i.describe() for i in self.issues],
        }


def shortcut(*gestures: str, id: str | None = None, description: str = "") -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Declare a keyboard shortcut on a plugin method.

    The first gesture is the preferred one; the rest are fallbacks used when an
    earlier one is already taken. Gestures are validated here, at import time, so
    a typo fails loudly with the offending string instead of silently never firing.
    """
    if not gestures:
        raise PluginShortcutError("shortcut() needs at least one gesture")
    normalized = tuple(normalize_gesture(g) for g in gestures)
    if len(set(normalized)) != len(normalized):
        raise PluginShortcutError(f"shortcut() got the same gesture twice: {gestures!r}")

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        shortcut_id = id or func.__name__
        if not _SHORTCUT_ID_RE.match(shortcut_id):
            raise PluginShortcutError(
                f"Shortcut id {shortcut_id!r} must match {_SHORTCUT_ID_RE.pattern}"
            )
        declared = list(getattr(func, "_nvgram_shortcuts", []))
        declared.append({"id": shortcut_id, "description": description, "gestures": normalized})
        func._nvgram_shortcuts = declared  # type: ignore[attr-defined]
        return func

    return decorator


def collect_shortcuts(instance: Any, plugin_id: str) -> list[ShortcutSpec]:
    """Read every ``@shortcut`` declared on a plugin instance's class and bases."""
    specs: list[ShortcutSpec] = []
    seen: set[str] = set()
    for cls in reversed(type(instance).__mro__):
        for attribute, value in vars(cls).items():
            declared = getattr(value, "_nvgram_shortcuts", None)
            if not declared:
                continue
            for entry in declared:
                if entry["id"] in seen:
                    continue
                seen.add(entry["id"])
                specs.append(
                    ShortcutSpec(
                        plugin_id=plugin_id,
                        shortcut_id=entry["id"],
                        description=entry["description"],
                        preferred=tuple(entry["gestures"]),
                        attribute=attribute,
                    )
                )
    return specs


def build_shortcut_table(declarations: Iterable[tuple[str, Sequence[ShortcutSpec]]],
                         handlers: dict[tuple[str, str], Callable[[], Any]] | None = None) -> ShortcutTable:
    """Resolve every plugin's preferred gestures into one table.

    Plugins are processed in plugin-id order so the outcome is deterministic:
    the same set of plugins always produces the same table.
    """
    handlers = handlers or {}
    bindings: dict[str, ShortcutBinding] = {}
    issues: list[ShortcutIssue] = []
    seen_ids: set[tuple[str, str]] = set()

    for plugin_id, specs in sorted(declarations, key=lambda item: item[0]):
        for spec in specs:
            key = (plugin_id, spec.shortcut_id)
            if key in seen_ids:
                issues.append(ShortcutIssue(
                    plugin_id, spec.shortcut_id, "duplicate", None,
                    f"Shortcut id {spec.shortcut_id!r} is declared twice by {plugin_id!r}",
                ))
                continue
            seen_ids.add(key)

            handler = handlers.get(key)
            if handler is None:
                issues.append(ShortcutIssue(
                    plugin_id, spec.shortcut_id, "invalid", spec.preferred[0] if spec.preferred else None,
                    f"Handler for {spec.shortcut_id!r} is missing on {plugin_id!r}",
                ))
                continue

            bound = False
            for index, gesture in enumerate(spec.preferred):
                holder = bindings.get(gesture)
                if holder is not None:
                    continue
                binding = ShortcutBinding(
                    plugin_id=plugin_id,
                    shortcut_id=spec.shortcut_id,
                    gesture=gesture,
                    preferred=spec.preferred,
                    description=spec.description,
                    handler=handler,
                    fallback_used=index > 0,
                )
                bindings[gesture] = binding
                if index > 0:
                    issues.append(ShortcutIssue(
                        plugin_id, spec.shortcut_id, "fallback", gesture,
                        f"{spec.preferred[0]} is held by "
                        f"{bindings[spec.preferred[0]].plugin_id if spec.preferred[0] in bindings else 'another plugin'}"
                        f", using {gesture} instead",
                    ))
                bound = True
                break

            if not bound:
                holder = bindings.get(spec.preferred[0])
                issues.append(ShortcutIssue(
                    plugin_id, spec.shortcut_id, "conflict", None,
                    f"Every preferred gesture is taken ({', '.join(spec.preferred)}); "
                    f"{spec.preferred[0]} belongs to "
                    f"{holder.plugin_id + '/' + holder.shortcut_id if holder else 'another plugin'}. "
                    "Shortcut not bound.",
                ))

    return ShortcutTable(bindings, issues)
