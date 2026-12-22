"""Tests for the process and desktop identity.

The failure mode this guards against is drift: the kernel name, the window class
and the desktop file each drifting apart, so the window stops being grouped with
its launcher icon and the process shows up as "Python 3". The most useful test
here is the one that checks all of them against each other.

Nothing in this file touches the process command line. Rewriting argv by hand is
memory the interpreter owns, and it crashed the application inside the Flatpak
runtime, so it is gone and test_no_command_line_rewriting_creeps_back keeps it
gone.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from nvgram import APP_TITLE
from nvgram.core import identity
from nvgram.core.identity import APP_NAME, PROCESS_NAME, PROCESS_NAME_MAX, WM_CLASS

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


def test_names_agree_across_every_layer() -> None:
    """One test, not several: what actually breaks is the names disagreeing."""
    assert APP_NAME == APP_TITLE, "the window name and the app title must match"
    assert PROCESS_NAME.islower() and PROCESS_NAME.isalnum()
    assert len(PROCESS_NAME) <= PROCESS_NAME_MAX

    entry = _desktop_entry()
    assert entry["Name"] == APP_NAME
    assert entry["StartupWMClass"] == WM_CLASS, "GNOME groups by this, so it must match"
    assert entry["Icon"] == WM_CLASS
    assert DESKTOP_FILE.stem == WM_CLASS, "the desktop file id must be the window class"
    assert entry["Exec"].split()[0].rsplit("/", 1)[-1] == PROCESS_NAME

    metainfo = METAINFO_FILE.read_text(encoding="utf-8")
    assert f"<id>{WM_CLASS}</id>" in metainfo
    assert f'<launchable type="desktop-id">{WM_CLASS}.desktop</launchable>' in metainfo

    manifest_lines = [line.strip() for line in MANIFEST_FILE.read_text(encoding="utf-8").splitlines()]
    assert f"id: {WM_CLASS}" in manifest_lines, "the Flatpak id and the window class must match"


def test_no_command_line_rewriting_creeps_back() -> None:
    """Guard: writing into the interpreter's argv block crashed the app once."""
    for name in ("set_command_line", "rewrite_argv", "_argv_bounds", "_rewrite_raw_argv"):
        assert not hasattr(identity, name), f"{name} writes to memory the interpreter owns"
    source = (REPO_ROOT / "src" / "nvgram" / "core" / "identity.py").read_text(encoding="utf-8")
    for forbidden in ("/proc/self/stat", "Py_GetArgcArgv", "memmove"):
        assert forbidden not in source, f"{forbidden} has no place in the identity module"


def test_apply_identity_runs_each_layer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(identity, "set_process_name", lambda name=None: calls.append("comm") or True)
    monkeypatch.setattr(
        identity, "set_desktop_identity", lambda **kwargs: calls.append("desktop") or True
    )
    identity.reset_for_tests()
    try:
        first = identity.apply_identity()
        second = identity.apply_identity()
    finally:
        identity.reset_for_tests()

    assert first == {"process_name": True, "desktop": True}
    assert second == first
    assert calls == ["comm", "desktop"], "each layer must be applied exactly once"


def test_unsupported_platform_is_a_quiet_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert identity.set_process_name() is False

    identity.reset_for_tests()
    try:
        result = identity.apply_identity()
    finally:
        identity.reset_for_tests()
    assert result["process_name"] is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process identity only")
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
