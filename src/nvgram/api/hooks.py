"""Declarative event hooks for plugins.

    from nvgram.api import Plugin, NewMessageReceived, hook

    class MyPlugin(Plugin):
        @hook(NewMessageReceived)
        def on_message(self, event) -> None:
            ...

The manager subscribes every declared hook when the plugin loads and removes
every subscription when the plugin is disabled or unloaded, so a disabled plugin
stops receiving events and stops running code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nvgram.api.errors import PluginAPIError
from nvgram.core.events import DomainEvent


@dataclass(slots=True, frozen=True)
class HookSpec:
    """One declared hook: which event, and which method handles it."""

    plugin_id: str
    event_type: type[DomainEvent]
    attribute: str

    @property
    def hook_name(self) -> str:
        """Namespaced hook name, unique across plugins and usable as a registry key."""
        return f"{self.plugin_id}.{self.event_type.__name__}.{self.attribute}"


def hook(event_type: type[DomainEvent]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Declare that a plugin method handles an event type."""
    if not isinstance(event_type, type) or not issubclass(event_type, DomainEvent):
        raise PluginAPIError(
            f"hook() expects a DomainEvent subclass, got {event_type!r}. "
            "Import the event class from nvgram.api."
        )

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        declared = list(getattr(func, "_nvgram_hooks", []))
        declared.append(event_type)
        func._nvgram_hooks = declared  # type: ignore[attr-defined]
        return func

    return decorator


def collect_hooks(instance: Any, plugin_id: str) -> list[HookSpec]:
    """Read every ``@hook`` declared on a plugin instance's class and bases."""
    specs: list[HookSpec] = []
    seen: set[tuple[type[DomainEvent], str]] = set()
    for cls in reversed(type(instance).__mro__):
        for attribute, value in vars(cls).items():
            declared = getattr(value, "_nvgram_hooks", None)
            if not declared:
                continue
            for event_type in declared:
                key = (event_type, attribute)
                if key in seen:
                    continue
                seen.add(key)
                specs.append(HookSpec(plugin_id=plugin_id, event_type=event_type, attribute=attribute))
    return specs
