"""Exception types shared by the plugin API and the plugin manager."""

from __future__ import annotations


class PluginError(Exception):
    """Base class for every error raised by the plugin system."""


class PluginManifestError(PluginError, ValueError):
    """A ``plugin.json`` is missing, malformed, or asks for something unsupported."""


class PluginAPIError(PluginError):
    """A plugin used the public API incorrectly (bad gesture, bad hook, closed context)."""


class PluginVersionError(PluginManifestError):
    """A plugin targets a plugin API version or an NVGram version this build cannot serve."""


class PluginShortcutError(PluginAPIError, ValueError):
    """A shortcut declaration is invalid, for example an unknown or bare gesture."""
