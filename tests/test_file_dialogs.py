"""Tests for portal-aware native file dialogs and sandbox-safe file saving."""

from __future__ import annotations

import ast
import errno
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from nvgram.ui import file_dialogs

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_sanitize_default_filename() -> None:
    assert file_dialogs.sanitize_default_filename("report.pdf") == "report.pdf"
    assert file_dialogs.sanitize_default_filename("/tmp/dir/report.pdf") == "report.pdf"
    assert file_dialogs.sanitize_default_filename(r"C:\Users\me\report.pdf") == "report.pdf"
    assert file_dialogs.sanitize_default_filename("bad\x00name.zip") == "badname.zip"
    assert file_dialogs.sanitize_default_filename("") == "download"
    assert file_dialogs.sanitize_default_filename("..") == "download"
    assert file_dialogs.sanitize_default_filename(".", fallback="photo.jpg") == "photo.jpg"


def test_is_portal_file_dialog_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("GTK_USE_PORTAL", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert file_dialogs.is_portal_file_dialog_preferred() is False

    monkeypatch.setenv("FLATPAK_ID", "in.ashuchoudhury.nvgram")
    assert file_dialogs.is_portal_file_dialog_preferred() is True

    monkeypatch.setenv("GTK_USE_PORTAL", "0")
    assert file_dialogs.is_portal_file_dialog_preferred() is False

    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setenv("GTK_USE_PORTAL", "1")
    assert file_dialogs.is_portal_file_dialog_preferred() is True

    monkeypatch.setattr(sys, "platform", "win32")
    assert file_dialogs.is_portal_file_dialog_preferred() is False


def test_is_portal_file_dialog_preferred_detects_flatpak_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("GTK_USE_PORTAL", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setattr(Path, "exists", lambda self: str(self) == "/.flatpak-info")
    assert file_dialogs.is_portal_file_dialog_preferred() is True


def test_prompt_save_file_uses_native_portal_chooser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_dialogs, "is_portal_file_dialog_preferred", lambda: True)
    calls: list[dict[str, object]] = []

    def fake_native(parent, title, *, action, accept_label, default_file="", multiple=False):
        calls.append(
            {
                "title": title,
                "action": action,
                "accept_label": accept_label,
                "default_file": default_file,
                "multiple": multiple,
            }
        )
        return ["/run/user/1000/doc/abc123/DragRacer.zip"]

    monkeypatch.setattr(file_dialogs, "_run_native_file_chooser", fake_native)
    result = file_dialogs.prompt_save_file(None, "Save File As", default_file="dir/DragRacer.zip")
    assert result == "/run/user/1000/doc/abc123/DragRacer.zip"
    assert calls == [
        {
            "title": "Save File As",
            "action": file_dialogs._GTK_FILE_CHOOSER_ACTION_SAVE,
            "accept_label": "_Save",
            "default_file": "DragRacer.zip",
            "multiple": False,
        }
    ]


def test_prompt_save_file_cancel_does_not_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_dialogs, "is_portal_file_dialog_preferred", lambda: True)
    monkeypatch.setattr(file_dialogs, "_run_native_file_chooser", lambda *a, **kw: [])
    wx_called = False

    class FakeFileDialog:
        def __init__(self, *a, **kw):
            nonlocal wx_called
            wx_called = True

    monkeypatch.setitem(sys.modules, "wx", types.SimpleNamespace(FileDialog=FakeFileDialog, ID_OK=1, FD_SAVE=1, FD_OVERWRITE_PROMPT=2))
    assert file_dialogs.prompt_save_file(None, "Save File As", default_file="x.bin") is None
    assert wx_called is False


def test_prompt_save_file_falls_back_to_wx_when_native_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_dialogs, "is_portal_file_dialog_preferred", lambda: True)
    monkeypatch.setattr(file_dialogs, "_run_native_file_chooser", lambda *a, **kw: None)

    destroyed = False

    class FakeFileDialog:
        def __init__(self, parent, title, defaultFile="", style=0):
            self.title = title
            self.defaultFile = defaultFile
            self.style = style

        def ShowModal(self) -> int:
            return 5100

        def GetPath(self) -> str:
            return "/tmp/fallback.zip"

        def Destroy(self) -> None:
            nonlocal destroyed
            destroyed = True

    fake_wx = types.SimpleNamespace(
        FileDialog=FakeFileDialog,
        ID_OK=5100,
        FD_SAVE=0x10,
        FD_OVERWRITE_PROMPT=0x20,
    )
    monkeypatch.setitem(sys.modules, "wx", fake_wx)
    assert file_dialogs.prompt_save_file(None, "Save File As", default_file="a/b.zip") == "/tmp/fallback.zip"
    assert destroyed is True


def test_prompt_open_files_uses_native_portal_chooser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_dialogs, "is_portal_file_dialog_preferred", lambda: True)
    monkeypatch.setattr(
        file_dialogs,
        "_run_native_file_chooser",
        lambda *a, **kw: ["/run/user/1000/doc/1/a.png", "/run/user/1000/doc/2/b.png"],
    )
    assert file_dialogs.prompt_open_files(None, "Attach File(s) to Send", multiple=True) == [
        "/run/user/1000/doc/1/a.png",
        "/run/user/1000/doc/2/b.png",
    ]


def test_copy_saved_file_copies_and_verifies_size(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    dest = tmp_path / "dest.bin"
    payload = b"hello world" * 100
    src.write_bytes(payload)

    written = file_dialogs.copy_saved_file(src, dest)
    assert written == len(payload)
    assert dest.read_bytes() == payload


def test_copy_saved_file_tolerates_fuse_fsync_einval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src.bin"
    dest = tmp_path / "dest.bin"
    src.write_bytes(b"portal bytes")

    def fake_fsync(_fd: int) -> None:
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(os, "fsync", fake_fsync)
    assert file_dialogs.copy_saved_file(src, dest) == len(b"portal bytes")
    assert dest.read_bytes() == b"portal bytes"


def test_copy_saved_file_propagates_enospc_from_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src.bin"
    dest = tmp_path / "dest.bin"
    src.write_bytes(b"portal bytes")

    def fake_fsync(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", fake_fsync)
    with pytest.raises(OSError) as exc_info:
        file_dialogs.copy_saved_file(src, dest)
    assert exc_info.value.errno == errno.ENOSPC


def test_copy_saved_file_samefile_is_noop(tmp_path: Path) -> None:
    src = tmp_path / "same.bin"
    src.write_bytes(b"keep me")
    assert file_dialogs.copy_saved_file(src, src) == len(b"keep me")
    assert src.read_bytes() == b"keep me"


def test_copy_saved_file_errors(tmp_path: Path) -> None:
    missing = tmp_path / "missing.bin"
    dest = tmp_path / "dest.bin"
    with pytest.raises(FileNotFoundError):
        file_dialogs.copy_saved_file(missing, dest)

    src = tmp_path / "src.bin"
    src.write_bytes(b"abc")
    with pytest.raises(IsADirectoryError):
        file_dialogs.copy_saved_file(src, tmp_path)

    with pytest.raises(ValueError):
        file_dialogs.copy_saved_file(src, "")


def test_copy_saved_file_does_not_call_copystat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src.bin"
    dest = tmp_path / "dest.bin"
    src.write_bytes(b"abc")

    copystat = MagicMock(side_effect=AssertionError("copystat must not be called"))
    monkeypatch.setattr("shutil.copystat", copystat)
    file_dialogs.copy_saved_file(src, dest)
    copystat.assert_not_called()


def test_ui_modules_do_not_bypass_file_dialogs() -> None:
    """Ensure chat_panel and profile_dialog use file_dialogs instead of raw wx.FileDialog/shutil.copy2."""
    for rel in ("src/nvgram/ui/chat_panel.py", "src/nvgram/ui/profile_dialog.py"):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"FileDialog", "copy2"}:
                raise AssertionError(f"{rel} still references .{node.attr} directly")
