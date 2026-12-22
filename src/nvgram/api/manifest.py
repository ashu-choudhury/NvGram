"""The ``plugin.json`` manifest, shared by the public API and the manager."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nvgram.api.errors import PluginManifestError, PluginVersionError
from nvgram.api.permissions import Permission, parse_permissions
from nvgram.api.version import API_VERSION
from nvgram.api.versions import parse_version

PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")


@dataclass(slots=True, frozen=True)
class PluginManifest:
    """Validated metadata from a plugin's ``plugin.json``.

    Required: ``id``, ``name``, ``version``, ``entry``.
    Optional: ``description``, ``author``, ``homepage``, ``api_version``,
    ``min_nvgram_version``, ``enabled_by_default``, ``permissions``.
    """

    id: str
    name: str
    version: str
    entry: str
    description: str = ""
    author: str = ""
    homepage: str = ""
    min_nvgram_version: str = ""
    enabled_by_default: bool = True
    api_version: int = API_VERSION
    permissions: frozenset[Permission] = frozenset()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PluginManifest":
        if not isinstance(raw, dict):
            raise PluginManifestError("plugin.json must be a JSON object")

        pid = str(raw.get("id", "")).strip()
        if not PLUGIN_ID_RE.match(pid):
            raise PluginManifestError(
                f"Invalid plugin id {pid!r}: must match {PLUGIN_ID_RE.pattern}"
            )

        name = str(raw.get("name", "")).strip()
        version = str(raw.get("version", "")).strip()
        entry = str(raw.get("entry", "")).strip()
        if not name:
            raise PluginManifestError(f"Plugin {pid!r}: missing required field 'name'")
        if not version:
            raise PluginManifestError(f"Plugin {pid!r}: missing required field 'version'")
        if not entry:
            raise PluginManifestError(f"Plugin {pid!r}: missing required field 'entry'")

        api_version = _parse_api_version(raw.get("api_version", API_VERSION), pid)
        if api_version > API_VERSION:
            raise PluginVersionError(
                f"Plugin {pid!r} targets plugin API version {api_version}, "
                f"but this NVGram implements version {API_VERSION}"
            )

        minimum = str(raw.get("min_nvgram_version", "") or "").strip()
        if minimum:
            try:
                parse_version(minimum)
            except ValueError as exc:
                raise PluginManifestError(
                    f"Plugin {pid!r}: min_nvgram_version {minimum!r} is not a version"
                ) from exc

        try:
            permissions = parse_permissions(raw.get("permissions"), plugin_id=pid)
        except ValueError as exc:
            raise PluginManifestError(str(exc)) from exc

        return cls(
            id=pid,
            name=name,
            version=version,
            entry=entry,
            description=str(raw.get("description", "") or ""),
            author=str(raw.get("author", "") or ""),
            homepage=str(raw.get("homepage", "") or ""),
            min_nvgram_version=minimum,
            enabled_by_default=bool(raw.get("enabled_by_default", True)),
            api_version=api_version,
            permissions=permissions,
        )

    @classmethod
    def from_file(cls, path: Path) -> "PluginManifest":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PluginManifestError(f"{path}: invalid JSON: {exc}") from exc
        return cls.from_dict(data)

    def permission_names(self) -> list[str]:
        """Sorted permission names, for logs and future UI."""
        return sorted(p.value for p in self.permissions)


def _parse_api_version(raw: Any, plugin_id: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise PluginManifestError(
            f"Plugin {plugin_id!r}: api_version must be an integer, got {type(raw).__name__}"
        )
    if raw < 1:
        raise PluginManifestError(f"Plugin {plugin_id!r}: api_version must be 1 or higher")
    return raw
