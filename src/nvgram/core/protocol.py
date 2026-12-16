"""OS-level tg:// protocol registration and single-instance IPC listener."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from nvgram.services.link_service import is_telegram_url

logger = logging.getLogger(__name__)


def extract_urls_from_argv(argv: list[str] | None = None) -> tuple[bool, list[str]]:
    """Parse CLI arguments for --register-protocol and Telegram URLs (t.me / tg://)."""
    args = sys.argv[1:] if argv is None else argv
    register_protocol = False
    urls: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--register-protocol":
            register_protocol = True
        elif arg == "--open-url" and i + 1 < len(args):
            i += 1
            candidate = args[i].strip()
            if is_telegram_url(candidate):
                urls.append(candidate)
        elif is_telegram_url(arg):
            urls.append(arg.strip())
        i += 1
    return register_protocol, urls


def build_launch_command(executable: str | None = None) -> str:
    """Return the shell command used by the OS to launch NVGram."""
    if executable:
        return f'"{executable}"'
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    nvgram_bin = os.environ.get("NVGRAM_LINUX_LAUNCHER") or shutil.which("nvgram")
    if nvgram_bin:
        return f'"{nvgram_bin}"'
    return f'"{sys.executable}" -m nvgram'


def _linux_desktop_dir(desktop_dir: Path | None = None) -> Path:
    if desktop_dir is not None:
        return desktop_dir
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "applications"


def register_tg_protocol(
    command: str | None = None,
    desktop_dir: Path | None = None,
) -> tuple[bool, str]:
    """Register NVGram as the OS-level handler for tg:// URIs."""
    cmd = build_launch_command(command)

    if sys.platform.startswith("linux"):
        try:
            apps_dir = _linux_desktop_dir(desktop_dir)
            apps_dir.mkdir(parents=True, exist_ok=True)
            desktop_file = apps_dir / "nvgram.desktop"
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=NVGram\n"
                "Comment=Accessible Telegram Desktop Client\n"
                f"Exec={cmd} %u\n"
                "Terminal=false\n"
                "Categories=Network;InstantMessaging;\n"
                "MimeType=x-scheme-handler/tg;\n"
                "NoDisplay=true\n"
            )
            desktop_file.write_text(content, encoding="utf-8")

            if shutil.which("xdg-mime"):
                subprocess.run(
                    ["xdg-mime", "default", "nvgram.desktop", "x-scheme-handler/tg"],
                    check=False,
                    capture_output=True,
                )
            if shutil.which("update-desktop-database"):
                subprocess.run(
                    ["update-desktop-database", str(apps_dir)],
                    check=False,
                    capture_output=True,
                )
            return True, f"Registered tg:// handler at {desktop_file}"
        except Exception as err:
            return False, f"Failed to register Linux tg:// handler: {err}"

    if sys.platform == "win32":
        try:
            import winreg

            base_key = r"Software\Classes\tg"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base_key) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Telegram Link")
                winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base_key}\shell\open\command") as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f'{cmd} "%1"')
            return True, "Registered tg:// handler in Windows Registry (HKCU)"
        except Exception as err:
            return False, f"Failed to register Windows tg:// handler: {err}"

    return False, f"OS protocol registration is not supported on {sys.platform}."


def is_tg_protocol_registered(desktop_dir: Path | None = None) -> bool:
    """Return True if NVGram is currently registered as the tg:// URI handler."""
    if sys.platform.startswith("linux"):
        desktop_file = _linux_desktop_dir(desktop_dir) / "nvgram.desktop"
        if not desktop_file.exists():
            return False
        if shutil.which("xdg-mime"):
            try:
                res = subprocess.run(
                    ["xdg-mime", "query", "default", "x-scheme-handler/tg"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                return res.stdout.strip() == "nvgram.desktop"
            except Exception:
                return True
        return True

    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Classes\tg\shell\open\command"
            ) as key:
                val, _ = winreg.QueryValueEx(key, "")
                return bool(val)
        except OSError:
            return False

    return False


CALL_ACTIONS = ("answer", "decline", "mute", "unmute", "hangup", "status", "focus")


class SingleInstanceBridge:
    """Local IPC bridge so secondary launches forward tg:// / t.me URLs to the running app."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._sock_path = data_dir / "nvgram.sock"
        self._port_path = data_dir / "nvgram.port"
        self._server: asyncio.AbstractServer | None = None

    def try_send(self, urls: list[str], *, focus: bool = True, timeout: float = 1.0, action: str = "") -> bool:
        """Forward *urls* to an already-running instance. Returns True if delivered."""
        if action and (not sys.platform.startswith("linux") or action not in CALL_ACTIONS):
            return False
        payload = json.dumps({"urls": urls, "focus": focus, "action": action}).encode("utf-8") + b"\n"

        if os.name != "nt":
            if not self._sock_path.exists():
                return False
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(timeout)
                    sock.connect(str(self._sock_path))
                    sock.sendall(payload)
                return True
            except OSError:
                return False

        if not self._port_path.exists():
            return False
        try:
            port = int(self._port_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            self._port_path.unlink(missing_ok=True)
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
                sock.sendall(payload)
            return True
        except OSError:
            self._port_path.unlink(missing_ok=True)
            return False

    async def start_server(
        self, on_message: Callable[[list[str], bool], None],
        on_action: Callable[[str], None] | None = None,
    ) -> None:
        """Start listening on the local IPC endpoint for incoming URLs."""
        self._data_dir.mkdir(parents=True, exist_ok=True)

        async def _handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if raw:
                    data = json.loads(raw.decode("utf-8"))
                    action = data.get("action")
                    if action:
                        if sys.platform.startswith("linux") and on_action and action in CALL_ACTIONS:
                            on_action(action)
                        return
                    urls = [
                        str(u).strip()
                        for u in data.get("urls", ())
                        if isinstance(u, str) and is_telegram_url(u)
                    ]
                    focus = bool(data.get("focus", True))
                    on_message(urls, focus)
            except Exception as err:
                logger.debug("IPC client handling error: %s", err)
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

        if os.name != "nt":
            self._sock_path.unlink(missing_ok=True)
            self._server = await asyncio.start_unix_server(
                _handle_client, path=str(self._sock_path), start_serving=False
            )
            self._sock_path.chmod(0o600)
            await self._server.start_serving()
        else:
            self._port_path.unlink(missing_ok=True)
            self._server = await asyncio.start_server(_handle_client, "127.0.0.1", 0)
            sockets = self._server.sockets
            if sockets:
                port = int(sockets[0].getsockname()[1])
                self._port_path.write_text(str(port), encoding="utf-8")

    async def stop(self) -> None:
        """Shut down the IPC server and remove the socket/port file."""
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
        self._sock_path.unlink(missing_ok=True)
        self._port_path.unlink(missing_ok=True)
