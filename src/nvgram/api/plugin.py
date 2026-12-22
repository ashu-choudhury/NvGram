"""The Plugin base class.

Subclass it and override only what you need. The public API is a convenience
layer, not a boundary: a plugin is ordinary Python running in-process, so it may
also import any ``nvgram`` module, patch any object and replace any method. The
base class exists so that the common case, an add-on with a hook and a shortcut,
takes three lines instead of twenty.
"""

from __future__ import annotations

import logging
from typing import Any

from nvgram.api.context import PluginContext
from nvgram.api.hooks import HookSpec, collect_hooks
from nvgram.api.shortcuts import ShortcutSpec, collect_shortcuts
from nvgram.api.version import API_VERSION


class Plugin:
    """Base class for an NVGram plugin."""

    #: The plugin API version this class was written against.
    api_version: int = API_VERSION

    #: Set by the plugin manager before ``on_load`` runs.
    ctx: PluginContext

    def on_load(self, ctx: PluginContext) -> None:
        """Called once when the plugin is loaded, before it is enabled."""
        self.ctx = ctx

    def on_enable(self) -> None:
        """Called when the plugin becomes active. Register dynamic work here."""

    def on_disable(self) -> None:
        """Called when the plugin is being disabled or unloaded. Undo work here."""

    def on_unload(self) -> None:
        """Called last, when the plugin is unloaded. Release resources here."""

    def on_main_frame_ready(self, main_frame: Any) -> None:
        """Called once the signed-in main window exists, and on every later reload of it."""

    @property
    def log(self) -> logging.Logger:
        """This plugin's logger. Writes to the app log and to its own log file."""
        return self.ctx.logger

    def shortcuts(self) -> list[ShortcutSpec]:
        """Every ``@shortcut`` this plugin declares."""
        return collect_shortcuts(self, self.ctx.plugin_id)

    def hooks(self) -> list[HookSpec]:
        """Every ``@hook`` this plugin declares."""
        return collect_hooks(self, self.ctx.plugin_id)
