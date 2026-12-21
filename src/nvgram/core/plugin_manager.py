"""Unrestricted, NVDA-style in-process Python plugin loader and lifecycle manager.

Plugins run directly inside the NVGram process with zero Python-level restrictions:
they can import the full stdlib, any ``nvgram.*`` module, monkey-patch live objects,
and bundle both pure-Python (``lib/``) and native (``native/<os>-<arch>/``) libraries.
The only hard boundary is the OS / Flatpak sandbox itself.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import traceback
import types
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
PluginSource = Literal["builtin", "user"]
PluginStatus = Literal["discovered", "loaded", "enabled", "disabled", "error"]


def detect_platform_tag() -> str:
    """Return normalized ``<os>-<arch>`` tag used for ``native/<os>-<arch>/`` folders."""
    os_map = {"linux": "linux", "darwin": "darwin", "win32": "windows", "cygwin": "windows"}
    os_name = os_map.get(sys.platform, sys.platform.lower())
    machine = platform.machine().lower()
    arch_map = {
        "amd64": "x86_64",
        "x86-64": "x86_64",
        "x64": "x86_64",
        "arm64": "aarch64",
    }
    arch = arch_map.get(machine, machine)
    return f"{os_name}-{arch}"


def _builtin_plugins_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "plugins"


@dataclass(slots=True, frozen=True)
class PluginManifest:
    """Validated metadata loaded from a plugin's ``plugin.json`` file."""

    id: str
    name: str
    version: str
    entry: str
    description: str = ""
    author: str = ""
    homepage: str = ""
    min_nvgram_version: str = ""
    enabled_by_default: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PluginManifest:
        if not isinstance(raw, dict):
            raise ValueError("plugin.json must be a JSON object")
        pid = str(raw.get("id", "")).strip()
        if not _PLUGIN_ID_RE.match(pid):
            raise ValueError(
                f"Invalid plugin id {pid!r}: must match {_PLUGIN_ID_RE.pattern}"
            )
        name = str(raw.get("name", "")).strip()
        version = str(raw.get("version", "")).strip()
        entry = str(raw.get("entry", "")).strip()
        if not name:
            raise ValueError(f"Plugin {pid!r}: missing required field 'name'")
        if not version:
            raise ValueError(f"Plugin {pid!r}: missing required field 'version'")
        if not entry:
            raise ValueError(f"Plugin {pid!r}: missing required field 'entry'")
        return cls(
            id=pid,
            name=name,
            version=version,
            entry=entry,
            description=str(raw.get("description", "") or ""),
            author=str(raw.get("author", "") or ""),
            homepage=str(raw.get("homepage", "") or ""),
            min_nvgram_version=str(raw.get("min_nvgram_version", "") or ""),
            enabled_by_default=bool(raw.get("enabled_by_default", True)),
        )

    @classmethod
    def from_file(cls, path: Path) -> PluginManifest:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)


@dataclass(slots=True)
class PluginContext:
    """Convenience handle passed to plugins (shortcut to live objects, not a restriction)."""

    manifest: PluginManifest
    plugin_dir: Path
    data_dir: Path
    lib_dir: Path
    native_dir: Path
    logger: logging.Logger
    app: Any = None
    main_frame: Any = None

    @property
    def bus(self) -> Any:
        return getattr(self.app, "bus", None)

    @property
    def client(self) -> Any:
        return getattr(self.app, "client_svc", None)

    @property
    def auth_svc(self) -> Any:
        return getattr(self.app, "auth_svc", None)

    @property
    def chat_svc(self) -> Any:
        return getattr(self.app, "chat_svc", None)

    @property
    def msg_svc(self) -> Any:
        return getattr(self.app, "msg_svc", None)

    @property
    def secret_svc(self) -> Any:
        return getattr(self.app, "secret_svc", None)

    @property
    def settings_svc(self) -> Any:
        return getattr(self.app, "settings_svc", None)

    @property
    def call_svc(self) -> Any:
        return getattr(self.app, "call_svc", None)

    @property
    def audio_svc(self) -> Any:
        return getattr(self.app, "audio_svc", None)

    @property
    def link_svc(self) -> Any:
        return getattr(self.app, "link_svc", None)

    @property
    def speech_svc(self) -> Any:
        return getattr(self.app, "speech_svc", None)

    @property
    def run_async(self) -> Any:
        return getattr(self.app, "run_async", None)


@dataclass(slots=True)
class LoadedPlugin:
    """Runtime tracking record for a discovered plugin."""

    manifest: PluginManifest
    source: PluginSource
    plugin_dir: Path
    status: PluginStatus = "discovered"
    enabled: bool = True
    module_name: str = ""
    module: types.ModuleType | None = None
    instance: Any = None
    ctx: PluginContext | None = None
    last_error: str = ""
    added_paths: list[str] = field(default_factory=list)


class _FunctionPluginAdapter:
    """Adapts a module exposing bare ``on_load`` / ``on_enable`` functions."""

    def __init__(self, module: types.ModuleType) -> None:
        self._mod = module

    def on_load(self, ctx: PluginContext) -> None:
        fn = getattr(self._mod, "on_load", None)
        if callable(fn):
            fn(ctx)

    def on_enable(self) -> None:
        fn = getattr(self._mod, "on_enable", None)
        if callable(fn):
            fn()

    def on_main_frame_ready(self, main_frame: Any) -> None:
        fn = getattr(self._mod, "on_main_frame_ready", None)
        if callable(fn):
            fn(main_frame)

    def on_disable(self) -> None:
        fn = getattr(self._mod, "on_disable", None)
        if callable(fn):
            fn()

    def on_unload(self) -> None:
        fn = getattr(self._mod, "on_unload", None)
        if callable(fn):
            fn()


class PluginManager:
    """Discovers, loads, isolates, reloads, installs, and unloads NVGram plugins."""

    def __init__(
        self,
        *,
        app: Any = None,
        user_dir: Path,
        data_root: Path,
        state_path: Path,
        builtin_dir: Path | None = None,
        safe_mode: bool = False,
        platform_tag: str | None = None,
    ) -> None:
        self.app = app
        self.user_dir = Path(user_dir)
        self.data_root = Path(data_root)
        self.state_path = Path(state_path)
        self.builtin_dir = Path(builtin_dir) if builtin_dir is not None else _builtin_plugins_dir()
        self.safe_mode = bool(safe_mode)
        self.platform_tag = platform_tag or detect_platform_tag()

        self._plugins: dict[str, LoadedPlugin] = {}
        self._enabled_overrides: dict[str, bool] = self._load_state()
        self._main_frame: Any = None
        self.errors: dict[str, str] = {}

    # --- State Persistence ---

    def _load_state(self) -> dict[str, bool]:
        if not self.state_path.is_file():
            return {}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            enabled = raw.get("enabled", {}) if isinstance(raw, dict) else {}
            if isinstance(enabled, dict):
                return {str(k): bool(v) for k, v in enabled.items()}
        except Exception:
            logger.warning("Could not read plugin state from %s", self.state_path, exc_info=True)
        return {}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "enabled": self._enabled_overrides}, indent=2, sort_keys=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.state_path.parent,
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            try:
                tmp.write(payload)
                tmp.flush()
                tmp.close()
                tmp_path.replace(self.state_path)
            finally:
                tmp_path.unlink(missing_ok=True)

    # --- Discovery ---

    def _scan_dir(self, root: Path, source: PluginSource) -> dict[str, LoadedPlugin]:
        found: dict[str, LoadedPlugin] = {}
        if not root.is_dir():
            return found
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith((".", "_")):
                continue
            manifest_path = child / "plugin.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = PluginManifest.from_file(manifest_path)
            except Exception as exc:
                msg = f"{child.name}: invalid manifest: {exc}"
                logger.warning("Skipping plugin %s", msg)
                self.errors[child.name] = msg
                continue
            enabled = self._enabled_overrides.get(manifest.id, manifest.enabled_by_default)
            found[manifest.id] = LoadedPlugin(
                manifest=manifest,
                source=source,
                plugin_dir=child,
                status="discovered",
                enabled=enabled,
            )
        return found

    def discover(self) -> list[LoadedPlugin]:
        """Scan built-in and user plugin directories (user plugins override built-ins)."""
        self.errors.clear()
        discovered = self._scan_dir(self.builtin_dir, "builtin")
        for pid, rec in self._scan_dir(self.user_dir, "user").items():
            if pid in discovered:
                logger.info("User plugin %r overrides built-in plugin", pid)
            discovered[pid] = rec
        # Preserve already-loaded instances if re-discovering
        merged: dict[str, LoadedPlugin] = {}
        for pid, rec in discovered.items():
            existing = self._plugins.get(pid)
            if existing is not None and existing.plugin_dir == rec.plugin_dir and existing.instance is not None:
                merged[pid] = existing
            else:
                merged[pid] = rec
        self._plugins = merged
        return self.list_plugins()

    def list_plugins(self) -> list[LoadedPlugin]:
        return [self._plugins[pid] for pid in sorted(self._plugins)]

    def get_plugin(self, plugin_id: str) -> LoadedPlugin | None:
        return self._plugins.get(plugin_id)

    # --- Path Wiring & Module Loading ---

    def _attach_paths(self, rec: LoadedPlugin) -> tuple[Path, Path]:
        lib_dir = rec.plugin_dir / "lib"
        native_dir = rec.plugin_dir / "native" / self.platform_tag
        for candidate in (native_dir, lib_dir):
            if candidate.is_dir():
                p = str(candidate)
                if p not in sys.path:
                    sys.path.insert(0, p)
                    rec.added_paths.append(p)
        return lib_dir, native_dir

    def _detach_paths(self, rec: LoadedPlugin) -> None:
        for p in rec.added_paths:
            while p in sys.path:
                sys.path.remove(p)
        rec.added_paths.clear()

    def _resolve_entry_file(self, plugin_dir: Path, mod_part: str) -> Path:
        rel = mod_part.replace(".", os.sep)
        py_file = plugin_dir / f"{rel}.py"
        if py_file.is_file():
            return py_file
        pkg_init = plugin_dir / rel / "__init__.py"
        if pkg_init.is_file():
            return pkg_init
        raise FileNotFoundError(f"Entry module {mod_part!r} not found in {plugin_dir}")

    def _import_plugin(self, rec: LoadedPlugin) -> tuple[str, types.ModuleType, Any]:
        entry = rec.manifest.entry
        if ":" in entry:
            mod_part, sym_name = entry.split(":", 1)
        else:
            mod_part, sym_name = entry, ""

        entry_file = self._resolve_entry_file(rec.plugin_dir, mod_part)
        ns_name = f"nvgram_ext_{rec.manifest.id.replace('-', '_')}"
        is_pkg = entry_file.name == "__init__.py"

        spec = importlib.util.spec_from_file_location(
            ns_name,
            entry_file,
            submodule_search_locations=[str(rec.plugin_dir)] if is_pkg else None,
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot build import spec for {entry_file}")

        module = importlib.util.module_from_spec(spec)
        sys.modules[ns_name] = module
        spec.loader.exec_module(module)

        if sym_name:
            target = getattr(module, sym_name)
            instance = target() if isinstance(target, type) else target
        elif hasattr(module, "Plugin"):
            target = getattr(module, "Plugin")
            instance = target() if isinstance(target, type) else target
        else:
            instance = _FunctionPluginAdapter(module)
        return ns_name, module, instance

    def _clear_plugin_modules(self, rec: LoadedPlugin) -> None:
        if not rec.module_name:
            return
        prefix = f"{rec.module_name}."
        for name in list(sys.modules):
            if name == rec.module_name or name.startswith(prefix):
                sys.modules.pop(name, None)
        rec.module_name = ""
        rec.module = None

    def _record_error(self, rec: LoadedPlugin, exc: BaseException) -> None:
        tb = traceback.format_exc()
        rec.status = "error"
        rec.last_error = f"{type(exc).__name__}: {exc}"
        self.errors[rec.manifest.id] = rec.last_error
        logger.error("Plugin %r failed: %s\n%s", rec.manifest.id, rec.last_error, tb)

    # --- Lifecycle Operations ---

    def _load_one(self, rec: LoadedPlugin) -> bool:
        if rec.instance is not None:
            return True
        lib_dir, native_dir = self._attach_paths(rec)
        data_dir = self.data_root / rec.manifest.id
        data_dir.mkdir(parents=True, exist_ok=True)
        ctx = PluginContext(
            manifest=rec.manifest,
            plugin_dir=rec.plugin_dir,
            data_dir=data_dir,
            lib_dir=lib_dir,
            native_dir=native_dir,
            logger=logging.getLogger(f"nvgram.plugins.{rec.manifest.id}"),
            app=self.app,
            main_frame=self._main_frame,
        )
        rec.ctx = ctx
        try:
            mod_name, module, instance = self._import_plugin(rec)
            rec.module_name = mod_name
            rec.module = module
            rec.instance = instance
            on_load = getattr(instance, "on_load", None)
            if callable(on_load):
                on_load(ctx)
            rec.status = "loaded"
            rec.last_error = ""
            return True
        except Exception as exc:
            self._clear_plugin_modules(rec)
            self._detach_paths(rec)
            rec.instance = None
            self._record_error(rec, exc)
            return False

    def _enable_one(self, rec: LoadedPlugin) -> bool:
        if rec.status == "enabled":
            return True
        if rec.instance is None and not self._load_one(rec):
            return False
        try:
            on_enable = getattr(rec.instance, "on_enable", None)
            if callable(on_enable):
                on_enable()
            rec.status = "enabled"
            rec.enabled = True
            rec.last_error = ""
            if self._main_frame is not None:
                if rec.ctx is not None:
                    rec.ctx.main_frame = self._main_frame
                on_ready = getattr(rec.instance, "on_main_frame_ready", None)
                if callable(on_ready):
                    on_ready(self._main_frame)
            return True
        except Exception as exc:
            self._record_error(rec, exc)
            return False

    def _disable_one(self, rec: LoadedPlugin) -> None:
        if rec.instance is not None and rec.status == "enabled":
            try:
                on_disable = getattr(rec.instance, "on_disable", None)
                if callable(on_disable):
                    on_disable()
            except Exception as exc:
                self._record_error(rec, exc)
        rec.enabled = False
        if rec.status != "error":
            rec.status = "disabled"

    def _unload_one(self, rec: LoadedPlugin) -> None:
        if rec.status == "enabled":
            try:
                on_disable = getattr(rec.instance, "on_disable", None)
                if callable(on_disable):
                    on_disable()
            except Exception as exc:
                self._record_error(rec, exc)
        if rec.instance is not None:
            try:
                on_unload = getattr(rec.instance, "on_unload", None)
                if callable(on_unload):
                    on_unload()
            except Exception as exc:
                self._record_error(rec, exc)
        rec.instance = None
        rec.ctx = None
        self._clear_plugin_modules(rec)
        self._detach_paths(rec)
        if rec.status != "error":
            rec.status = "discovered"

    def load_all(self) -> None:
        """Discover all plugins and load/enable enabled ones (no-op in safe mode)."""
        if self.safe_mode:
            logger.info("Safe mode active: skipping plugin loading")
            return
        for rec in self.discover():
            if not rec.enabled:
                rec.status = "disabled"
                continue
            if self._load_one(rec):
                self._enable_one(rec)

    def enable(self, plugin_id: str) -> bool:
        """Enable a discovered plugin and persist its enabled state."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        self._enabled_overrides[plugin_id] = True
        self._save_state()
        return self._enable_one(rec)

    def disable(self, plugin_id: str) -> bool:
        """Disable a plugin and persist its disabled state."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        self._disable_one(rec)
        self._enabled_overrides[plugin_id] = False
        self._save_state()
        return True

    def reload(self, plugin_id: str) -> bool:
        """Unload, re-read manifest, re-import, and re-enable (if enabled) a plugin."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        was_enabled = rec.enabled
        self._unload_one(rec)
        # Clear cached bytecode so rapid edits with identical size/mtime always reload fresh source.
        for cache_dir in rec.plugin_dir.rglob("__pycache__"):
            shutil.rmtree(cache_dir, ignore_errors=True)
        importlib.invalidate_caches()
        manifest_path = rec.plugin_dir / "plugin.json"
        try:
            rec.manifest = PluginManifest.from_file(manifest_path)
        except Exception as exc:
            self._record_error(rec, exc)
            return False
        rec.enabled = was_enabled
        if not self._load_one(rec):
            return False
        if was_enabled:
            return self._enable_one(rec)
        rec.status = "disabled"
        return True

    def notify_main_frame_ready(self, main_frame: Any) -> None:
        """Notify all enabled plugins that ``MainFrame`` is created and ready."""
        self._main_frame = main_frame
        for rec in self.list_plugins():
            if rec.status != "enabled" or rec.instance is None:
                continue
            if rec.ctx is not None:
                rec.ctx.main_frame = main_frame
            on_ready = getattr(rec.instance, "on_main_frame_ready", None)
            if not callable(on_ready):
                continue
            try:
                on_ready(main_frame)
            except Exception as exc:
                self._record_error(rec, exc)

    def unload_all(self) -> None:
        """Cleanly disable and unload all loaded plugins."""
        for rec in list(self._plugins.values()):
            if rec.instance is not None or rec.added_paths:
                self._unload_one(rec)

    # --- Archive Install & Removal (Pure Python, No External Tools) ---

    def install_archive(self, archive_path: Path, *, overwrite: bool = True) -> PluginManifest:
        """Install a ``.zip`` / ``.nvgram-plugin`` archive into ``user_dir``.

        Rejects path-traversal entries (``..`` or absolute paths). Supports either
        a root-level ``plugin.json`` or a single top-level directory containing it.
        """
        archive_path = Path(archive_path)
        if not archive_path.is_file():
            raise FileNotFoundError(f"Plugin archive not found: {archive_path}")

        self.user_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="nvgram-plugin-extract-") as tmp:
            extract_root = Path(tmp).resolve()
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    name = info.filename.replace("\\", "/")
                    if name.startswith("/") or ".." in Path(name).parts:
                        raise ValueError(f"Unsafe archive entry rejected: {info.filename!r}")
                    target = (extract_root / name).resolve()
                    if target != extract_root and extract_root not in target.parents:
                        raise ValueError(f"Unsafe archive entry rejected: {info.filename!r}")
                zf.extractall(extract_root)

            if (extract_root / "plugin.json").is_file():
                plugin_root = extract_root
            else:
                subdirs = [p for p in extract_root.iterdir() if p.is_dir()]
                if len(subdirs) == 1 and (subdirs[0] / "plugin.json").is_file():
                    plugin_root = subdirs[0]
                else:
                    raise ValueError("Archive must contain plugin.json at root or inside a single top-level folder")

            manifest = PluginManifest.from_file(plugin_root / "plugin.json")
            dest = self.user_dir / manifest.id
            if dest.exists():
                if not overwrite:
                    raise FileExistsError(f"Plugin {manifest.id!r} is already installed")
                existing = self._plugins.get(manifest.id)
                if existing is not None and existing.source == "user":
                    self._unload_one(existing)
                shutil.rmtree(dest)
            shutil.copytree(plugin_root, dest)

        self.discover()
        return manifest

    def remove_plugin(self, plugin_id: str) -> bool:
        """Unload and delete a user plugin (refuses to delete built-in plugins)."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        if rec.source == "builtin":
            raise ValueError(f"Cannot remove built-in plugin {plugin_id!r}; disable it instead")
        self._unload_one(rec)
        if rec.plugin_dir.exists():
            shutil.rmtree(rec.plugin_dir)
        self._plugins.pop(plugin_id, None)
        if plugin_id in self._enabled_overrides:
            self._enabled_overrides.pop(plugin_id, None)
            self._save_state()
        return True
