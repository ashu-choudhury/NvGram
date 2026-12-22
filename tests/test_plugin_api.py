"""Tests for the public plugin API: versions, permissions, shortcuts, hooks, teardown.

These cover the contract a plugin author writes against, plus the manager
behaviour that makes the contract true: real detach on disable, enforced
minimum versions, a single resolved gesture table, and failures that survive
outside stderr.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from nvgram.api import (
    API_VERSION,
    NewMessageReceived,
    Permission,
    Plugin,
    PluginAPIError,
    PluginManifestError,
    PluginShortcutError,
    PluginVersionError,
    build_shortcut_table,
    collect_shortcuts,
    compare_versions,
    normalize_gesture,
    parse_permissions,
    parse_version,
    satisfies_minimum,
    shortcut,
)
from nvgram.core.event_bus import EventBus
from nvgram.core.plugin_manager import PluginManager

class _FakeApp:
    """Minimal stand-in for NVGramApp: an event bus and nothing else."""

    def __init__(self) -> None:
        self.bus = EventBus()


def _write_plugin(
    root: Path,
    plugin_id: str,
    code: str,
    *,
    version: str = "1.0.0",
    entry: str = "__init__:Plugin",
    enabled_by_default: bool = True,
    extra_files: dict[str, str] | None = None,
    extra_manifest: dict[str, Any] | None = None,
) -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "id": plugin_id,
        "name": f"Plugin {plugin_id}",
        "version": version,
        "entry": entry,
        "enabled_by_default": enabled_by_default,
    }
    manifest.update(extra_manifest or {})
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
        builtin_dir=kwargs.pop("builtin_dir", tmp_path / "builtin"),
        user_dir=tmp_path / "user",
        data_root=tmp_path / "data",
        state_path=tmp_path / "plugins.json",
        **kwargs,
    )


# --- versions and manifest -------------------------------------------------


def test_api_version_is_exported() -> None:
    assert API_VERSION == 1
    assert Plugin.api_version == API_VERSION


def test_manifest_defaults_to_current_api_version(tmp_path: Path) -> None:
    pdir = _write_plugin(tmp_path / "user", "plain", "class Plugin: pass\n")
    manifest = __import__("nvgram.api", fromlist=["PluginManifest"]).PluginManifest.from_file(
        pdir / "plugin.json"
    )
    assert manifest.api_version == API_VERSION
    assert manifest.permissions == frozenset()


def test_manifest_rejects_newer_api_version(tmp_path: Path) -> None:
    pdir = _write_plugin(
        tmp_path / "user", "future", "class Plugin: pass\n", extra_manifest={"api_version": 2}
    )
    from nvgram.api import PluginManifest

    with pytest.raises(PluginVersionError, match="plugin API version 2"):
        PluginManifest.from_file(pdir / "plugin.json")

    pm = _make_manager(tmp_path)
    assert pm.discover() == []
    assert "future" in pm.errors


def test_manifest_rejects_non_integer_api_version(tmp_path: Path) -> None:
    from nvgram.api import PluginManifest

    pdir = _write_plugin(
        tmp_path / "user", "textual", "class Plugin: pass\n", extra_manifest={"api_version": "1"}
    )
    with pytest.raises(PluginManifestError, match="api_version must be an integer"):
        PluginManifest.from_file(pdir / "plugin.json")


def test_permissions_parse_and_reject_unknown() -> None:
    assert parse_permissions(None) == frozenset()
    assert parse_permissions("network") == frozenset({Permission.NETWORK})
    assert parse_permissions(["network", " Files "]) == frozenset(
        {Permission.NETWORK, Permission.FILES}
    )
    with pytest.raises(ValueError, match="unknown permission"):
        parse_permissions(["network", "telepathy"])
    with pytest.raises(ValueError, match="must be a list"):
        parse_permissions({"network": True})


def test_version_comparison_is_numeric_not_string() -> None:
    assert parse_version("2.0.5") == (2, 0, 5)
    assert parse_version("2.1.0-beta.1") == (2, 1, 0)
    assert compare_versions("2.0.10", "2.0.9") == 1
    assert compare_versions("2.1", "2.1.0") == 0
    assert compare_versions("2.0.5", "3.0") == -1
    assert satisfies_minimum("2.0.5", "2.0.5")
    assert satisfies_minimum("2.0.5", "2.0.4")
    assert not satisfies_minimum("2.0.5", "3.0.0")
    assert satisfies_minimum("2.0.5", "")
    with pytest.raises(ValueError):
        parse_version("banana")


def test_min_nvgram_version_refuses_to_load(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path / "user",
        "needs_future",
        "class Plugin:\n    def on_load(self, ctx):\n        ctx.data_dir.joinpath('ran').write_text('yes')\n",
        extra_manifest={"min_nvgram_version": "3.0.0"},
    )
    pm = _make_manager(tmp_path, app_version="2.0.5")
    pm.load_all()
    try:
        rec = pm.get_plugin("needs_future")
        assert rec is not None
        assert rec.status == "error"
        assert "requires NVGram 3.0.0" in rec.last_error
        assert not (tmp_path / "data" / "needs_future" / "ran").exists()
        assert rec.failures[-1].kind == "incompatible"
        log_text = (tmp_path / "data" / "needs_future" / "plugin.log").read_text()
        assert "requires NVGram 3.0.0" in log_text
    finally:
        pm.unload_all()


def test_min_nvgram_version_satisfied_loads(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path / "user",
        "current_enough",
        "class Plugin:\n    def on_load(self, ctx):\n        ctx.data_dir.joinpath('ran').write_text('yes')\n",
        extra_manifest={"min_nvgram_version": "2.0.0"},
    )
    pm = _make_manager(tmp_path, app_version="2.0.5")
    pm.load_all()
    try:
        assert pm.get_plugin("current_enough").status == "enabled"
        assert (tmp_path / "data" / "current_enough" / "ran").read_text() == "yes"
    finally:
        pm.unload_all()


# --- gestures --------------------------------------------------------------


def test_gesture_normalization() -> None:
    assert normalize_gesture("Ctrl+Alt+M") == "ctrl+alt+m"
    assert normalize_gesture("ALT+CTRL+m") == "ctrl+alt+m"
    assert normalize_gesture("control+option+shift+m") == "ctrl+alt+shift+m"
    assert normalize_gesture("ctrl+PageDown") == "ctrl+pagedown"
    assert normalize_gesture("Shift+F5") == "shift+f5"
    with pytest.raises(PluginShortcutError, match="needs Ctrl, Alt or Win"):
        normalize_gesture("m")
    with pytest.raises(PluginShortcutError, match="unknown key"):
        normalize_gesture("Ctrl+Banana")
    with pytest.raises(PluginShortcutError, match="more than one key"):
        normalize_gesture("Ctrl+A+B")
    with pytest.raises(PluginShortcutError, match="repeated modifier"):
        normalize_gesture("Ctrl+Ctrl+M")


def test_shortcut_decorator_validates_at_declaration() -> None:
    with pytest.raises(PluginShortcutError):
        shortcut("NoModifier")
    with pytest.raises(PluginShortcutError, match="at least one gesture"):
        shortcut()

    class Example:
        @shortcut("Ctrl+Alt+A", "Ctrl+Alt+B", id="go", description="Go")
        def go(self) -> None:
            pass

    specs = collect_shortcuts(Example(), "example")
    assert len(specs) == 1
    assert specs[0].shortcut_id == "go"
    assert specs[0].preferred == ("ctrl+alt+a", "ctrl+alt+b")
    assert specs[0].description == "Go"


def test_shortcut_collision_falls_back_and_reports() -> None:
    class Alpha:
        @shortcut("Ctrl+Alt+X", id="act")
        def act(self) -> None:
            pass

    class Beta:
        @shortcut("Ctrl+Alt+X", "Ctrl+Alt+Shift+X", id="act")
        def act(self) -> None:
            pass

    class Gamma:
        @shortcut("Ctrl+Alt+X", id="act")
        def act(self) -> None:
            pass

    alpha, beta, gamma = Alpha(), Beta(), Gamma()
    handlers = {
        ("alpha", "act"): alpha.act,
        ("beta", "act"): beta.act,
        ("gamma", "act"): gamma.act,
    }
    table = build_shortcut_table(
        [
            ("gamma", collect_shortcuts(gamma, "gamma")),
            ("beta", collect_shortcuts(beta, "beta")),
            ("alpha", collect_shortcuts(alpha, "alpha")),
        ],
        handlers,
    )

    # Deterministic: the alphabetically first plugin keeps the contested gesture.
    assert table.resolve("ctrl+alt+x").plugin_id == "alpha"
    beta_binding = table.for_plugin("beta")[0]
    assert beta_binding.gesture == "ctrl+alt+shift+x"
    assert beta_binding.fallback_used is True
    assert table.for_plugin("gamma") == []
    conflicts = table.conflicts()
    assert len(conflicts) == 1
    assert conflicts[0].plugin_id == "gamma"
    assert "alpha/act" in conflicts[0].detail
    kinds = {i.kind for i in table.issues}
    assert kinds == {"fallback", "conflict"}


def test_dispatch_shortcut_runs_the_handler(tmp_path: Path) -> None:
    marker = tmp_path / "fired.txt"
    code = f"""
from nvgram.api import Plugin, shortcut

class Plugin(Plugin):
    @shortcut("Ctrl+Alt+F", id="fire")
    def fire(self):
        from pathlib import Path
        Path({str(marker)!r}).write_text("fired")
"""
    _write_plugin(tmp_path / "user", "firer", code)
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        assert pm.dispatch_shortcut("ctrl+alt+f") is True
        assert marker.read_text() == "fired"
        assert pm.dispatch_shortcut("ctrl+alt+9") is False
    finally:
        pm.unload_all()


# --- hooks, teardown, storage ----------------------------------------------


_HOOK_PLUGIN = """
from nvgram.api import NewMessageReceived, Plugin as Base, hook

class Plugin(Base):
    @hook(NewMessageReceived)
    def on_message(self, event):
        path = self.ctx.data_dir / "hits.txt"
        path.write_text((path.read_text() if path.exists() else "") + "x")
"""


def test_hook_receives_events_and_disable_detaches_everything(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path / "user",
        "counter",
        _HOOK_PLUGIN,
        extra_files={"lib/helper_mod.py": "VAL = 1\n"},
    )
    app = _FakeApp()
    pm = _make_manager(tmp_path, app=app)
    lib_path = str(tmp_path / "user" / "counter" / "lib")
    pm.load_all()
    try:
        rec = pm.get_plugin("counter")
        assert rec.status == "enabled"
        assert [spec.event_type for spec in rec.hook_specs] == [NewMessageReceived]
        assert [spec.hook_name for spec in rec.hook_specs] == [
            "counter.NewMessageReceived.on_message"
        ]
        assert lib_path in sys.path

        asyncio.run(app.bus.publish(NewMessageReceived(chat_id=1, message={})))
        hits = tmp_path / "data" / "counter" / "hits.txt"
        assert hits.read_text() == "x"

        # Disable must stop code, subscriptions, modules and sys.path entries.
        assert pm.disable("counter") is True
        rec = pm.get_plugin("counter")
        assert rec.status == "disabled"
        assert rec.enabled is False
        assert rec.instance is None
        assert rec.ctx is None
        assert "nvgram_ext_counter" not in sys.modules
        assert lib_path not in sys.path

        asyncio.run(app.bus.publish(NewMessageReceived(chat_id=1, message={})))
        assert hits.read_text() == "x", "a disabled plugin still received events"

        # And enable brings it back.
        assert pm.enable("counter") is True
        assert pm.get_plugin("counter").status == "enabled"
        assert lib_path in sys.path
        asyncio.run(app.bus.publish(NewMessageReceived(chat_id=1, message={})))
        assert hits.read_text() == "xx"
    finally:
        pm.unload_all()
    assert "nvgram_ext_counter" not in sys.modules
    assert lib_path not in sys.path


def test_hook_and_shortcut_metadata_helpers(tmp_path: Path) -> None:
    code = """
from nvgram.api import NewMessageReceived, Plugin, hook, shortcut

class Plugin(Plugin):
    @hook(NewMessageReceived)
    def on_message(self, event):
        pass

    @shortcut("Ctrl+Alt+H", id="hello")
    def hello(self):
        pass
"""
    _write_plugin(tmp_path / "user", "meta", code)
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        instance = pm.get_plugin("meta").instance
        assert [s.shortcut_id for s in instance.shortcuts()] == ["hello"]
        assert [h.attribute for h in instance.hooks()] == ["on_message"]
        assert isinstance(instance, Plugin)
    finally:
        pm.unload_all()


def test_settings_are_per_plugin_and_persist(tmp_path: Path) -> None:
    code = """
from nvgram.api import Plugin

class Plugin(Plugin):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.settings.set("greeting", "hello")
        ctx.settings.update({"count": ctx.settings.get("count", 0) + 1})
"""
    _write_plugin(tmp_path / "user", "stored", code)
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        settings_file = tmp_path / "data" / "stored" / "settings.json"
        assert settings_file.is_file()
        payload = json.loads(settings_file.read_text())
        assert payload["plugin_id"] == "stored"
        assert payload["values"] == {"greeting": "hello", "count": 1}
    finally:
        pm.unload_all()

    from nvgram.api import PluginSettings

    reopened = PluginSettings(tmp_path / "data" / "stored" / "settings.json", "stored")
    assert reopened.get("greeting") == "hello"
    assert reopened.delete("greeting") is True
    assert reopened.get("greeting") is None
    assert PluginSettings(tmp_path / "data" / "stored" / "settings.json", "stored").get(
        "greeting"
    ) is None


def test_context_namespacing_helpers(tmp_path: Path) -> None:
    code = """
from nvgram.api import Plugin

class Plugin(Plugin):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.settings.set("key", ctx.namespaced("key"))
        ctx.settings.set("earcon", ctx.earcon("ping"))
"""
    _write_plugin(tmp_path / "user", "names", code)
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        values = json.loads((tmp_path / "data" / "names" / "settings.json").read_text())["values"]
        assert values == {"key": "names.key", "earcon": "names.ping"}
    finally:
        pm.unload_all()


def test_closed_context_refuses_new_subscriptions(tmp_path: Path) -> None:
    _write_plugin(tmp_path / "user", "closer", "class Plugin: pass\n")
    pm = _make_manager(tmp_path, app=_FakeApp())
    pm.load_all()
    ctx = pm.get_plugin("closer").ctx
    pm.unload_all()

    assert ctx is not None
    assert ctx.closed is True
    with pytest.raises(PluginAPIError):
        ctx.on(NewMessageReceived, lambda event: None)
    with pytest.raises(PluginAPIError):
        ctx.emit(NewMessageReceived(chat_id=1, message={}))


# --- failures, logs, report ------------------------------------------------


def test_failure_is_structured_and_written_to_the_plugin_log(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path / "user",
        "explodes",
        "class Plugin:\n    def on_load(self, ctx):\n        raise RuntimeError('boom')\n",
    )
    _write_plugin(tmp_path / "user", "fine", "class Plugin: pass\n")
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        log_text = (tmp_path / "data" / "explodes" / "plugin.log").read_text()
        assert "boom" in log_text
        assert "Traceback" in log_text

        report = pm.report()
        assert report["api_version"] == API_VERSION
        entry = next(p for p in report["plugins"] if p["id"] == "explodes")
        assert entry["status"] == "error"
        assert entry["errors"][-1]["kind"] == "lifecycle"
        assert entry["errors"][-1]["phase"] == "load"
        assert "boom" in entry["errors"][-1]["message"]
        assert entry["errors"][-1]["at"]
        assert "boom" in report["errors"]["explodes"]

        fine = next(p for p in report["plugins"] if p["id"] == "fine")
        assert fine["status"] == "enabled"
        assert fine["errors"] == []
    finally:
        pm.unload_all()


def test_report_exposes_permissions_and_shortcuts(tmp_path: Path) -> None:
    code = """
from nvgram.api import Plugin, shortcut

class Plugin(Plugin):
    @shortcut("Ctrl+Alt+R", id="run", description="Run it")
    def run(self):
        pass
"""
    _write_plugin(
        tmp_path / "user",
        "declared",
        code,
        extra_manifest={"permissions": ["network", "files"]},
    )
    pm = _make_manager(tmp_path)
    pm.load_all()
    try:
        entry = next(p for p in pm.report()["plugins"] if p["id"] == "declared")
        assert entry["permissions"] == ["files", "network"]
        assert entry["shortcuts"][0]["shortcut_id"] == "run"
        assert entry["shortcuts"][0]["preferred"] == ["ctrl+alt+r"]
        assert pm.report()["shortcuts"]["bindings"][0]["gesture"] == "ctrl+alt+r"
    finally:
        pm.unload_all()
