"""Headless unit tests for NVGram's unrestricted NVDA-style PluginManager."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from nvgram.core.plugin_manager import PluginManager, PluginManifest, detect_platform_tag


def _write_plugin(
    root: Path,
    plugin_id: str,
    code: str,
    *,
    name: str | None = None,
    version: str = "1.0.0",
    entry: str = "__init__:Plugin",
    enabled_by_default: bool = True,
    extra_files: dict[str, str] | None = None,
) -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": plugin_id,
        "name": name or f"Plugin {plugin_id}",
        "version": version,
        "entry": entry,
        "enabled_by_default": enabled_by_default,
    }
    (pdir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (pdir / "__init__.py").write_text(code, encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        fp = pdir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    return pdir


def _make_manager(tmp_path: Path, **kwargs: Any) -> PluginManager:
    return PluginManager(
        app=kwargs.pop("app", None),
        builtin_dir=tmp_path / "builtin",
        user_dir=tmp_path / "user",
        data_root=tmp_path / "data",
        state_path=tmp_path / "plugins.json",
        **kwargs,
    )


def test_discover_builtin_and_user_with_user_override(tmp_path: Path) -> None:
    _write_plugin(tmp_path / "builtin", "alpha", "class Plugin: pass\n", name="Builtin Alpha")
    _write_plugin(tmp_path / "builtin", "beta", "class Plugin: pass\n", name="Builtin Beta")
    _write_plugin(tmp_path / "user", "alpha", "class Plugin: pass\n", name="User Alpha")
    _write_plugin(tmp_path / "user", "gamma", "class Plugin: pass\n", name="User Gamma")

    pm = _make_manager(tmp_path)
    plugins = {p.manifest.id: p for p in pm.discover()}
    assert set(plugins) == {"alpha", "beta", "gamma"}
    assert plugins["alpha"].source == "user"
    assert plugins["alpha"].manifest.name == "User Alpha"
    assert plugins["beta"].source == "builtin"
    assert plugins["gamma"].source == "user"


def test_invalid_manifest_rejected_without_crashing(tmp_path: Path) -> None:
    bad = tmp_path / "user" / "BadID"
    bad.mkdir(parents=True)
    (bad / "plugin.json").write_text(
        json.dumps({"id": "BAD ID!", "name": "Bad", "version": "1.0", "entry": "__init__:Plugin"}),
        encoding="utf-8",
    )
    missing = tmp_path / "user" / "missing_entry"
    missing.mkdir(parents=True)
    (missing / "plugin.json").write_text(
        json.dumps({"id": "missing_entry", "name": "No Entry", "version": "1.0"}),
        encoding="utf-8",
    )

    pm = _make_manager(tmp_path)
    assert pm.discover() == []
    assert "BadID" in pm.errors
    assert "missing_entry" in pm.errors


def test_full_lifecycle_and_unrestricted_monkey_patching(tmp_path: Path) -> None:
    class _FakeApp:
        def __init__(self) -> None:
            self.events: list[str] = []
            self.bus = object()

        def greet(self) -> str:
            return "original"

    app = _FakeApp()
    code = """
import sqlite3

class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        ctx.app.events.append("load")
        # Full stdlib access (sqlite3) & live monkey-patching on app
        conn = sqlite3.connect(":memory:")
        conn.close()
        ctx.app.greet = lambda: "patched"

    def on_enable(self):
        self.ctx.app.events.append("enable")

    def on_main_frame_ready(self, frame):
        self.ctx.app.events.append(f"frame:{frame}")

    def on_disable(self):
        self.ctx.app.events.append("disable")

    def on_unload(self):
        self.ctx.app.events.append("unload")
"""
    _write_plugin(tmp_path / "user", "patcher", code)
    pm = _make_manager(tmp_path, app=app)
    pm.load_all()
    try:
        assert app.greet() == "patched"
        pm.notify_main_frame_ready("MAIN")
        assert app.events == ["load", "enable", "frame:MAIN"]
        assert pm.get_plugin("patcher").status == "enabled"
        assert (tmp_path / "data" / "patcher").is_dir()
    finally:
        pm.unload_all()
    assert app.events == ["load", "enable", "frame:MAIN", "disable", "unload"]


def test_lib_and_native_dirs_attached_and_detached(tmp_path: Path) -> None:
    tag = detect_platform_tag()
    code = """
import helper_mod
import native_stub

class Plugin:
    def on_load(self, ctx):
        ctx.data_dir.joinpath("out.txt").write_text(f"{helper_mod.VAL}:{native_stub.TAG}")
"""
    _write_plugin(
        tmp_path / "user",
        "native_demo",
        code,
        extra_files={
            "lib/helper_mod.py": "VAL = 'pylib'\n",
            f"native/{tag}/native_stub.py": f"TAG = '{tag}'\n",
        },
    )
    pm = _make_manager(tmp_path)
    lib_path = str(tmp_path / "user" / "native_demo" / "lib")
    native_path = str(tmp_path / "user" / "native_demo" / "native" / tag)
    pm.load_all()
    try:
        assert lib_path in sys.path
        assert native_path in sys.path
        assert (tmp_path / "data" / "native_demo" / "out.txt").read_text() == f"pylib:{tag}"
    finally:
        pm.unload_all()
    assert lib_path not in sys.path
    assert native_path not in sys.path
    sys.modules.pop("helper_mod", None)
    sys.modules.pop("native_stub", None)


def test_crash_isolation_and_safe_mode(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path / "user",
        "broken",
        "class Plugin:\n    def on_load(self, ctx):\n        raise RuntimeError('boom')\n",
    )
    _write_plugin(
        tmp_path / "user",
        "healthy",
        "class Plugin:\n    def on_load(self, ctx):\n        ctx.data_dir.joinpath('ok').write_text('yes')\n",
    )

    # Safe mode skips everything.
    safe_pm = _make_manager(tmp_path, safe_mode=True)
    safe_pm.load_all()
    assert not (tmp_path / "data" / "healthy" / "ok").exists()

    # Normal mode isolates broken plugin while loading healthy sibling.
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        assert pm.get_plugin("broken").status == "error"
        assert "boom" in pm.get_plugin("broken").last_error
        assert pm.get_plugin("healthy").status == "enabled"
        assert (tmp_path / "data" / "healthy" / "ok").read_text() == "yes"
    finally:
        pm.unload_all()


def test_reload_picks_up_disk_changes(tmp_path: Path) -> None:
    pdir = _write_plugin(
        tmp_path / "user",
        "reloader",
        "class Plugin:\n    def on_load(self, ctx):\n        ctx.data_dir.joinpath('v').write_text('1')\n",
    )
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        assert (tmp_path / "data" / "reloader" / "v").read_text() == "1"
        (pdir / "__init__.py").write_text(
            "class Plugin:\n    def on_load(self, ctx):\n        ctx.data_dir.joinpath('v').write_text('2')\n",
            encoding="utf-8",
        )
        assert pm.reload("reloader") is True
        assert (tmp_path / "data" / "reloader" / "v").read_text() == "2"
    finally:
        pm.unload_all()


def test_state_persists_across_restarts(tmp_path: Path) -> None:
    _write_plugin(tmp_path / "user", "toggle_me", "class Plugin: pass\n")
    pm1 = _make_manager(tmp_path)
    pm1.load_all()
    assert pm1.disable("toggle_me") is True
    assert pm1.get_plugin("toggle_me").status == "disabled"
    pm1.unload_all()

    pm2 = _make_manager(tmp_path)
    pm2.load_all()
    try:
        assert pm2.get_plugin("toggle_me").enabled is False
        assert pm2.get_plugin("toggle_me").status == "disabled"
    finally:
        pm2.unload_all()


def test_install_archive_flat_nested_and_rejects_traversal(tmp_path: Path) -> None:
    pm = _make_manager(tmp_path)

    # Nested top-level folder archive
    nested_zip = tmp_path / "nested.nvgram-plugin"
    with zipfile.ZipFile(nested_zip, "w") as zf:
        zf.writestr(
            "demo_pkg/plugin.json",
            json.dumps({"id": "demo_pkg", "name": "Demo", "version": "1.0.0", "entry": "__init__:Plugin"}),
        )
        zf.writestr("demo_pkg/__init__.py", "class Plugin: pass\n")
    manifest = pm.install_archive(nested_zip)
    assert isinstance(manifest, PluginManifest)
    assert manifest.id == "demo_pkg"
    assert (tmp_path / "user" / "demo_pkg" / "plugin.json").is_file()

    # Path traversal rejected
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "nope")
    with pytest.raises(ValueError, match="Unsafe archive entry"):
        pm.install_archive(evil_zip)


def test_remove_user_plugin_and_refuse_builtin_removal(tmp_path: Path) -> None:
    _write_plugin(tmp_path / "builtin", "core_mod", "class Plugin: pass\n")
    _write_plugin(tmp_path / "user", "custom_mod", "class Plugin: pass\n")

    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        with pytest.raises(ValueError, match="built-in"):
            pm.remove_plugin("core_mod")
        assert pm.remove_plugin("custom_mod") is True
        assert not (tmp_path / "user" / "custom_mod").exists()
        assert pm.get_plugin("custom_mod") is None
    finally:
        pm.unload_all()
