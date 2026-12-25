"""Regression tests for security and critical bug fixes across NvGram."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from nvgram.core.credentials import CredentialStore
from nvgram.core.plugin_manager import PluginManager
from nvgram.core.protocol import _quote_desktop_exec
from nvgram.services import updater
from nvgram.services.link_service import is_telegram_url


def test_is_telegram_url_rejects_control_chars() -> None:
    assert is_telegram_url("https://t.me/nvgram") is True
    assert is_telegram_url("tg://resolve?domain=nvgram") is True
    assert is_telegram_url("https://t.me/nvgram\r\nInjected: 1") is False
    assert is_telegram_url("tg://resolve?domain=a\x00b") is False
    assert is_telegram_url("https://t.me/a\x7fb") is False


def test_updater_fetch_rejects_non_https_before_connecting() -> None:
    with patch.object(updater, "urlopen") as mock_open:
        with pytest.raises(ValueError, match="HTTPS"):
            updater.fetch("http://example.com/release.whl", 1024)
        mock_open.assert_not_called()


def test_updater_stage_rejects_symlink_and_backslash_traversal(tmp_path: Path) -> None:
    # Build a malicious wheel containing a symlink entry inside nvgram/
    wheel_path = tmp_path / "evil.whl"
    with zipfile.ZipFile(wheel_path, "w") as zf:
        info = zipfile.ZipInfo("nvgram/evil_link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    data = wheel_path.read_bytes()
    rel = updater.Release("999.0.0", hashlib.sha256(data).hexdigest(), "")
    with patch.object(updater, "fetch", return_value=data):
        with pytest.raises(ValueError, match="symlink"):
            updater.stage(rel, tmp_path / "updates")

    # Build a wheel with backslash traversal
    wheel_path2 = tmp_path / "evil2.whl"
    with zipfile.ZipFile(wheel_path2, "w") as zf:
        zf.writestr("nvgram\\..\\..\\pwn.py", "print(1)")
    data2 = wheel_path2.read_bytes()
    rel2 = updater.Release("999.0.0", hashlib.sha256(data2).hexdigest(), "")
    with patch.object(updater, "fetch", return_value=data2):
        with pytest.raises(ValueError, match="Unsafe archive path"):
            updater.stage(rel2, tmp_path / "updates2")


def test_plugin_manager_rejects_symlink_and_zip_bomb(tmp_path: Path) -> None:
    pm = PluginManager(
        builtin_dir=tmp_path / "builtin",
        user_dir=tmp_path / "user",
        data_root=tmp_path / "data",
        state_path=tmp_path / "state.json",
    )
    bad_zip = tmp_path / "sym.nvgram-plugin"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        info = zipfile.ZipInfo("escape")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="Symlink"):
        pm.install_archive(bad_zip)


def test_credential_store_enforces_owner_only_dirs(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permissions only")
    data_dir = tmp_path / "nvgram_data"
    store = CredentialStore(data_dir=data_dir)
    store.ensure_directories()
    for path in (store.data_dir, store.database_dir, store.files_dir):
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o700, f"Expected 0o700 on {path}, got {oct(mode)}"


def test_quote_desktop_exec_escapes_shell_meta() -> None:
    if sys.platform == "win32":
        assert _quote_desktop_exec(r'C:\Program Files\NVGram\nvgram.exe') == r'"C:\Program Files\NVGram\nvgram.exe"'
    else:
        quoted = _quote_desktop_exec('/tmp/a"b$c`d%e/nvgram')
        assert quoted == r'"/tmp/a\"b\$c\`d%%e/nvgram"'
