"""Tests for the process name.

Two incidents shaped this file, so it guards against both:

* rewriting the process command line, which writes memory the interpreter owns
  and crashed the app on CPython 3.14 in the Flatpak;
* importing PyGObject before wx initialises GTK, which double-initialises the
  GObject type system and aborts the process.

Both are now forbidden by tests, not just absent. The names-agree test keeps the
desktop file, the Flatpak manifest and the metainfo from drifting apart, because
that drift is what stops a window being grouped with its launcher icon.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from nvgram import APP_TITLE
from nvgram.core import identity
from nvgram.core.identity import PROCESS_NAME, PROCESS_NAME_MAX

REPO_ROOT = Path(__file__).resolve().parents[1]
FLATPAK_DIR = REPO_ROOT / "packaging" / "flatpak"
DESKTOP_FILE = FLATPAK_DIR / "in.ashuchoudhury.nvgram.desktop"
METAINFO_FILE = FLATPAK_DIR / "in.ashuchoudhury.nvgram.metainfo.xml"
MANIFEST_FILE = FLATPAK_DIR / "in.ashuchoudhury.nvgram.yml"


def _desktop_entry() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in DESKTOP_FILE.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith(("#", "[")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        entries[key.strip()] = value.strip()
    return entries


def test_names_agree_across_the_desktop_files() -> None:
    """One test, not several: what actually breaks is the names disagreeing."""
    entry = _desktop_entry()
    app_id = entry["StartupWMClass"]

    assert PROCESS_NAME.islower() and PROCESS_NAME.isalnum()
    assert len(PROCESS_NAME) <= PROCESS_NAME_MAX
    assert entry["Name"] == APP_TITLE
    assert entry["Icon"] == app_id
    assert DESKTOP_FILE.stem == app_id, "the desktop file id must be the application id"
    assert entry["Exec"].split()[0].rsplit("/", 1)[-1] == PROCESS_NAME

    metainfo = METAINFO_FILE.read_text(encoding="utf-8")
    assert f"<id>{app_id}</id>" in metainfo
    assert f'<launchable type="desktop-id">{app_id}.desktop</launchable>' in metainfo

    manifest_lines = [
        line.strip() for line in MANIFEST_FILE.read_text(encoding="utf-8").splitlines()
    ]
    assert f"id: {app_id}" in manifest_lines, "the Flatpak id and the window class must match"


def test_no_command_line_rewriting_creeps_back() -> None:
    """Writing into the interpreter's argv block crashed the app once."""
    for name in ("set_command_line", "rewrite_argv", "_argv_bounds", "_rewrite_raw_argv"):
        assert not hasattr(identity, name), f"{name} writes to memory the interpreter owns"
    source = (REPO_ROOT / "src" / "nvgram" / "core" / "identity.py").read_text(encoding="utf-8")
    for forbidden in ("/proc/self/stat", "Py_GetArgcArgv", "memmove"):
        assert forbidden not in source, f"{forbidden} has no place in the identity module"


def test_no_toolkit_import_creeps_back() -> None:
    """Importing PyGObject before wx initialises GTK aborted the process once.

    Checked by parsing the module rather than grepping it, so the docstring is
    free to name GLib and Gdk while explaining why they are not used here. What
    is forbidden is an import or a call, which is the actual failure mode.
    """
    for name in ("set_desktop_identity", "set_prgname", "set_program_class"):
        assert not hasattr(identity, name), f"{name} would import a toolkit too early"

    tree = ast.parse((REPO_ROOT / "src" / "nvgram" / "core" / "identity.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in {"gi", "Gtk", "Gdk", "GLib"}, f"imports {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            assert root not in {"gi", "Gtk", "Gdk", "GLib"}, f"imports from {node.module}"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in {
                "set_prgname",
                "set_application_name",
                "set_program_class",
            }, f"calls {node.attr}, which needs a toolkit"


def test_importing_the_identity_module_pulls_in_no_toolkit() -> None:
    script = f"""
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("identity_under_test", {str(REPO_ROOT / "src" / "nvgram" / "core" / "identity.py")!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(json.dumps(sorted(m for m in sys.modules if m == "gi" or m.startswith("gi."))))
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == []


def test_apply_identity_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(identity, "set_process_name", lambda name=None: calls.append("comm") or True)
    identity.reset_for_tests()
    try:
        first = identity.apply_identity()
        second = identity.apply_identity()
    finally:
        identity.reset_for_tests()

    assert first == {"process_name": True}
    assert second == first
    assert calls == ["comm"], "the name must be set exactly once"


def test_unsupported_platform_is_a_quiet_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert identity.set_process_name() is False

    identity.reset_for_tests()
    try:
        result = identity.apply_identity()
    finally:
        identity.reset_for_tests()
    assert result["process_name"] is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process name only")
def test_a_real_process_is_renamed_and_keeps_its_arguments() -> None:
    script = f"""
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("identity_under_test", {str(REPO_ROOT / "src" / "nvgram" / "core" / "identity.py")!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
result = module.apply_identity()
print(json.dumps({{
    "result": result,
    "comm": open("/proc/self/comm").read().strip(),
    "argv": sys.argv,
}}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, "alpha", "beta"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])

    assert payload["comm"] == PROCESS_NAME, "the kernel name is what a system monitor reads"
    assert payload["argv"] == ["-c", "alpha", "beta"], "arguments must be left alone"
    assert payload["result"]["process_name"] is True
