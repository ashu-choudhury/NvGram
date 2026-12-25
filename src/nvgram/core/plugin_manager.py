"""Unrestricted, NVDA-style in-process Python plugin loader and lifecycle manager.

Plugins are ordinary Python running inside the NVGram process. They may import
the full standard library and any ``nvgram`` module, monkey-patch live objects,
and bundle both pure-Python (``lib/``) and native (``native/<os>-<arch>/``)
libraries. The only hard boundary is the OS or Flatpak sandbox itself.

``nvgram.api`` is the convenience layer: it exists so registering an add-on, a
shortcut or a hook takes a few lines instead of twenty. It does not limit what a
plugin may reach for.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import os
import platform
import shutil
import sys
import tempfile
import traceback
import types
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal

from nvgram.api.context import PluginContext
from nvgram.api.hooks import HookSpec, collect_hooks
from nvgram.api.manifest import PluginManifest
from nvgram.api.shortcuts import (
    ShortcutSpec,
    ShortcutTable,
    build_shortcut_table,
    collect_shortcuts,
)
from nvgram.api.version import API_VERSION
from nvgram.api.versions import satisfies_minimum

logger = logging.getLogger(__name__)

PluginSource = Literal["builtin", "user"]
PluginStatus = Literal["discovered", "loaded", "enabled", "disabled", "error"]

#: Error kinds recorded per plugin, for a future UI and for the log file.
ERROR_KINDS = (
    "manifest",
    "incompatible",
    "import",
    "hook",
    "lifecycle",
    "shortcut",
    "runtime",
)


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


def current_app_version() -> str:
    """The running NVGram version, used to enforce ``min_nvgram_version``."""
    from nvgram import __version__

    return __version__


@dataclass(slots=True, frozen=True)
class PluginFailure:
    """One structured failure, enough for a UI to render without parsing strings."""

    plugin_id: str
    kind: str
    message: str
    phase: str
    traceback_text: str = ""
    at: str = ""

    def describe(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "kind": self.kind,
            "message": self.message,
            "phase": self.phase,
            "traceback": self.traceback_text,
            "at": self.at,
        }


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
    failures: list[PluginFailure] = field(default_factory=list)
    shortcut_specs: list[ShortcutSpec] = field(default_factory=list)
    hook_specs: list[HookSpec] = field(default_factory=list)
    log_handler: logging.Handler | None = None

    def error_text(self) -> str:
        return self.failures[-1].message if self.failures else self.last_error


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
        app_version: str | None = None,
    ) -> None:
        self.app = app
        self.user_dir = Path(user_dir)
        self.data_root = Path(data_root)
        self.state_path = Path(state_path)
        self.builtin_dir = Path(builtin_dir) if builtin_dir is not None else _builtin_plugins_dir()
        self.safe_mode = bool(safe_mode)
        self.platform_tag = platform_tag or detect_platform_tag()
        self.app_version = app_version or current_app_version()

        self._plugins: dict[str, LoadedPlugin] = {}
        self._enabled_overrides: dict[str, bool] = self._load_state()
        self._main_frame: Any = None
        self.errors: dict[str, str] = {}
        self._shortcuts = ShortcutTable()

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
                logger.warning("Skipping plugin %s: invalid manifest: %s", child.name, exc,
                               exc_info=True)
                msg = f"{child.name}: invalid manifest: {exc}"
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

    # --- Per-plugin log file ---

    def _plugin_logger(self, plugin_id: str) -> logging.Logger:
        return logging.getLogger(f"nvgram.plugins.{plugin_id}")

    def _attach_log(self, rec: LoadedPlugin, data_dir: Path) -> None:
        if rec.log_handler is not None:
            return
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                data_dir / "plugin.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8"
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
            handler.setLevel(logging.INFO)
            plugin_logger = self._plugin_logger(rec.manifest.id)
            # The plugin's own file records INFO even when the app log is quieter,
            # so a failure is always written down somewhere a user can read it.
            plugin_logger.setLevel(logging.INFO)
            plugin_logger.addHandler(handler)
            rec.log_handler = handler
        except Exception:
            logger.warning("Could not open a log file for plugin %r", rec.manifest.id, exc_info=True)

    def _detach_log(self, rec: LoadedPlugin) -> None:
        handler = rec.log_handler
        if handler is None:
            return
        try:
            self._plugin_logger(rec.manifest.id).removeHandler(handler)
            handler.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug("Closing log handler for %r failed", rec.manifest.id, exc_info=True)
        rec.log_handler = None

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

    # --- Error Recording ---

    def _record_failure(
        self,
        rec: LoadedPlugin,
        kind: str,
        phase: str,
        exc: BaseException | None = None,
        message: str | None = None,
    ) -> None:
        if exc is not None:
            logger.warning("Plugin %s failed in %s: %s", rec.manifest.id, phase, exc, exc_info=True)
        text = message or (f"{type(exc).__name__}: {exc}" if exc is not None else "unknown error")
        failure = PluginFailure(
            plugin_id=rec.manifest.id,
            kind=kind,
            message=text,
            phase=phase,
            traceback_text=traceback.format_exc() if exc is not None else "",
            at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        rec.failures.append(failure)
        rec.last_error = text
        rec.status = "error"
        self.errors[rec.manifest.id] = text
        self._plugin_logger(rec.manifest.id).error(
            "Plugin %r failed during %s (%s): %s\n%s",
            rec.manifest.id,
            phase,
            kind,
            text,
            failure.traceback_text,
        )

    # --- Lifecycle Operations ---

    def _subscribe_hooks(self, rec: LoadedPlugin) -> None:
        """Attach every declared ``@hook`` through the context, so teardown is automatic."""
        ctx = rec.ctx
        if ctx is None or ctx.bus is None:
            return
        for spec in rec.hook_specs:
            handler = getattr(rec.instance, spec.attribute, None)
            if not callable(handler):
                self._record_failure(
                    rec, "hook", "load",
                    message=f"hook {spec.attribute!r} is not callable",
                )
                continue
            try:
                ctx.on(spec.event_type, handler)
            except Exception as exc:
                self._record_failure(rec, "hook", "load", exc)

    def _release(self, rec: LoadedPlugin) -> None:
        """Detach everything a loaded plugin holds: subscriptions, modules, paths, log."""
        ctx = rec.ctx
        if ctx is not None:
            try:
                ctx.close()
            except Exception:  # pragma: no cover - defensive
                logger.debug("Closing context for %r failed", rec.manifest.id, exc_info=True)
        self._detach_log(rec)
        self._clear_plugin_modules(rec)
        self._detach_paths(rec)
        rec.instance = None
        rec.ctx = None

    def _load_one(self, rec: LoadedPlugin) -> bool:
        if rec.instance is not None:
            return True

        # Each load attempt starts from a clean error state, so a plugin that was
        # fixed on disk stops looking broken.
        rec.failures.clear()
        self.errors.pop(rec.manifest.id, None)

        minimum = rec.manifest.min_nvgram_version
        if not satisfies_minimum(self.app_version, minimum):
            self._attach_log(rec, self.data_root / rec.manifest.id)
            self._record_failure(
                rec, "incompatible", "load",
                message=(
                    f"requires NVGram {minimum} or newer, this is {self.app_version}. "
                    "Plugin not loaded."
                ),
            )
            self._detach_log(rec)
            return False

        lib_dir, native_dir = self._attach_paths(rec)
        data_dir = self.data_root / rec.manifest.id
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            logger.warning("Could not create data directory for %r", rec.manifest.id, exc_info=True)
        self._attach_log(rec, data_dir)

        ctx = PluginContext(
            manifest=rec.manifest,
            plugin_dir=rec.plugin_dir,
            data_dir=data_dir,
            lib_dir=lib_dir,
            native_dir=native_dir,
            logger=self._plugin_logger(rec.manifest.id),
            app=self.app,
            main_frame=self._main_frame,
        )
        rec.ctx = ctx

        phase = "import"
        try:
            mod_name, module, instance = self._import_plugin(rec)
            rec.module_name = mod_name
            rec.module = module
            rec.instance = instance
            if hasattr(instance, "ctx"):
                instance.ctx = ctx
            phase = "load"
            rec.hook_specs = collect_hooks(instance, rec.manifest.id)
            rec.shortcut_specs = collect_shortcuts(instance, rec.manifest.id)
            self._subscribe_hooks(rec)
            on_load = getattr(instance, "on_load", None)
            if callable(on_load):
                on_load(ctx)
            rec.status = "loaded"
            if not rec.failures:
                rec.last_error = ""
            self._plugin_logger(rec.manifest.id).info(
                "Loaded plugin %s %s (api %d, %d hook(s), %d shortcut(s))",
                rec.manifest.name,
                rec.manifest.version,
                rec.manifest.api_version,
                len(rec.hook_specs),
                len(rec.shortcut_specs),
            )
            return True
        except Exception as exc:
            self._record_failure(rec, "import" if phase == "import" else "lifecycle", phase, exc)
            self._release(rec)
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
            self._record_failure(rec, "lifecycle", "enable", exc)
            return False

    def _disable_one(self, rec: LoadedPlugin) -> None:
        """Stop a plugin completely: no code runs and no events arrive after this."""
        if rec.instance is not None and rec.status == "enabled":
            try:
                on_disable = getattr(rec.instance, "on_disable", None)
                if callable(on_disable):
                    on_disable()
            except Exception as exc:
                self._record_failure(rec, "lifecycle", "disable", exc)
        self._release(rec)
        rec.enabled = False
        if rec.status != "error":
            rec.status = "disabled"

    def _unload_one(self, rec: LoadedPlugin) -> None:
        if rec.status == "enabled" and rec.instance is not None:
            try:
                on_disable = getattr(rec.instance, "on_disable", None)
                if callable(on_disable):
                    on_disable()
            except Exception as exc:
                self._record_failure(rec, "lifecycle", "unload", exc)
        if rec.instance is not None:
            try:
                on_unload = getattr(rec.instance, "on_unload", None)
                if callable(on_unload):
                    on_unload()
            except Exception as exc:
                self._record_failure(rec, "lifecycle", "unload", exc)
        self._release(rec)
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
        self._rebuild_shortcuts()

    def enable(self, plugin_id: str) -> bool:
        """Enable a discovered plugin and persist its enabled state."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        self._enabled_overrides[plugin_id] = True
        self._save_state()
        ok = self._enable_one(rec)
        self._rebuild_shortcuts()
        return ok

    def disable(self, plugin_id: str) -> bool:
        """Disable a plugin, stop its code and its subscriptions, and persist the state."""
        rec = self._plugins.get(plugin_id)
        if rec is None:
            return False
        self._disable_one(rec)
        self._enabled_overrides[plugin_id] = False
        self._save_state()
        self._rebuild_shortcuts()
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
            self._record_failure(rec, "manifest", "reload", exc)
            self._rebuild_shortcuts()
            return False
        rec.enabled = was_enabled
        if not self._load_one(rec):
            self._rebuild_shortcuts()
            return False
        if was_enabled:
            ok = self._enable_one(rec)
            self._rebuild_shortcuts()
            return ok
        rec.status = "disabled"
        self._rebuild_shortcuts()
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
                self._record_failure(rec, "lifecycle", "main_frame_ready", exc)

    def unload_all(self) -> None:
        """Cleanly disable and unload all loaded plugins."""
        for rec in list(self._plugins.values()):
            if rec.instance is not None or rec.added_paths or rec.log_handler is not None:
                self._unload_one(rec)
        self._rebuild_shortcuts()

    # --- Shortcuts ---

    @property
    def shortcut_table(self) -> ShortcutTable:
        """The resolved gesture table across every enabled plugin."""
        return self._shortcuts

    def _rebuild_shortcuts(self) -> None:
        declarations: list[tuple[str, list[ShortcutSpec]]] = []
        handlers: dict[tuple[str, str], Any] = {}
        for rec in self.list_plugins():
            if rec.instance is None:
                continue
            try:
                rec.shortcut_specs = collect_shortcuts(rec.instance, rec.manifest.id)
            except Exception as exc:
                self._record_failure(rec, "shortcut", "scan", exc)
                continue
            if rec.status != "enabled":
                continue
            declarations.append((rec.manifest.id, rec.shortcut_specs))
            for spec in rec.shortcut_specs:
                handler = getattr(rec.instance, spec.attribute, None)
                if callable(handler):
                    handlers[(rec.manifest.id, spec.shortcut_id)] = handler
        self._shortcuts = build_shortcut_table(declarations, handlers)
        for issue in self._shortcuts.conflicts():
            logger.warning(
                "Shortcut conflict: plugin %r shortcut %r could not be bound. %s",
                issue.plugin_id, issue.shortcut_id, issue.detail,
            )
        for issue in self._shortcuts.issues:
            if issue.kind != "conflict":
                logger.info(
                    "Shortcut %s for plugin %r: %s",
                    issue.kind, issue.plugin_id, issue.detail,
                )

    def dispatch_shortcut(self, gesture: str) -> bool:
        """Run the handler bound to a gesture. Returns False when nothing is bound."""
        binding = self._shortcuts.resolve(gesture)
        if binding is None:
            return False
        try:
            binding.handler()
        except Exception as exc:
            rec = self._plugins.get(binding.plugin_id)
            if rec is not None:
                self._record_failure(rec, "runtime", f"shortcut:{binding.shortcut_id}", exc)
            else:  # pragma: no cover - defensive
                logger.exception("Shortcut %r failed", binding.shortcut_id)
        return True

    # --- Archive Install & Removal (Pure Python, No External Tools) ---

    def install_archive(self, archive_path: Path, *, overwrite: bool = True) -> PluginManifest:
        """Install a ``.zip`` / ``.nvgram-plugin`` archive into ``user_dir``.

        Rejects path-traversal entries (``..`` or absolute paths). Supports either
        a root-level ``plugin.json`` or a single top-level directory containing it.
        """
        archive_path = Path(archive_path)
        if not archive_path.is_file():
            raise FileNotFoundError(f"Plugin archive not found: {archive_path}")

        import stat

        max_plugin_bytes = 64 * 1024 * 1024
        self.user_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="nvgram-plugin-extract-") as tmp:
            extract_root = Path(tmp).resolve()
            with zipfile.ZipFile(archive_path, "r") as zf:
                written_total = 0
                for info in zf.infolist():
                    name = info.filename.replace("\\", "/")
                    parts = Path(name).parts
                    if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                        raise ValueError(f"Unsafe archive entry rejected: {info.filename!r}")
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise ValueError(f"Symlink archive entry rejected: {info.filename!r}")
                    target = (extract_root / name).resolve()
                    if target != extract_root and extract_root not in target.parents:
                        raise ValueError(f"Unsafe archive entry rejected: {info.filename!r}")
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            written_total += len(chunk)
                            if written_total > max_plugin_bytes:
                                raise ValueError("Plugin archive exceeds maximum expanded size")
                            dst.write(chunk)

            if (extract_root / "plugin.json").is_file():
                plugin_root = extract_root
            else:
                subdirs = [p for p in extract_root.iterdir() if p.is_dir()]
                if len(subdirs) == 1 and (subdirs[0] / "plugin.json").is_file():
                    plugin_root = subdirs[0]
                else:
                    raise ValueError("Archive must contain plugin.json at root or inside a single top-level folder")

            manifest = PluginManifest.from_file(plugin_root / "plugin.json")
            user_root = self.user_dir.resolve()
            dest = (user_root / manifest.id).resolve()
            if user_root not in dest.parents:
                raise ValueError(f"Unsafe plugin destination rejected: {manifest.id!r}")
            if dest.exists():
                if not overwrite:
                    raise FileExistsError(f"Plugin {manifest.id!r} is already installed")
                existing = self._plugins.get(manifest.id)
                if existing is not None and existing.source == "user":
                    self._unload_one(existing)
                shutil.rmtree(dest)
            shutil.copytree(plugin_root, dest, symlinks=False)

        self.discover()
        self._rebuild_shortcuts()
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
        self._rebuild_shortcuts()
        return True

    # --- Reporting ---

    def report(self) -> dict[str, Any]:
        """A structured snapshot of the whole plugin system, for logs and a future UI.

        Everything here is JSON-serialisable and correct without a UI reading it:
        what is installed, what state each plugin is in, what it declares, what
        failed and why, and which gesture belongs to whom.
        """
        plugins: list[dict[str, Any]] = []
        for rec in self.list_plugins():
            plugins.append(
                {
                    "id": rec.manifest.id,
                    "name": rec.manifest.name,
                    "version": rec.manifest.version,
                    "source": rec.source,
                    "status": rec.status,
                    "enabled": rec.enabled,
                    "api_version": rec.manifest.api_version,
                    "min_nvgram_version": rec.manifest.min_nvgram_version,
                    "permissions": rec.manifest.permission_names(),
                    "description": rec.manifest.description,
                    "author": rec.manifest.author,
                    "plugin_dir": str(rec.plugin_dir),
                    "data_dir": str(self.data_root / rec.manifest.id),
                    "hooks": [spec.hook_name for spec in rec.hook_specs],
                    "shortcuts": [spec.describe() for spec in rec.shortcut_specs],
                    "errors": [failure.describe() for failure in rec.failures],
                    "last_error": rec.last_error,
                }
            )
        return {
            "api_version": API_VERSION,
            "app_version": self.app_version,
            "safe_mode": self.safe_mode,
            "platform": self.platform_tag,
            "plugins": plugins,
            "shortcuts": self._shortcuts.describe(),
            "errors": dict(self.errors),
        }
