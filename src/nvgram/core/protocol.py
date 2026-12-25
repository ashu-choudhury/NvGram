"""OS-level tg:// protocol registration and single-instance IPC listener."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from nvgram.services.link_service import is_telegram_url
from nvgram.core.user_message import plain

logger = logging.getLogger(__name__)

FLATPAK_APP_ID = "in.ashuchoudhury.nvgram"
FLATPAK_DESKTOP_ID = f"{FLATPAK_APP_ID}.desktop"
NATIVE_DESKTOP_ID = "nvgram.desktop"
TG_SCHEME_MIME = "x-scheme-handler/tg"


def is_flatpak() -> bool:
    """Return True when running inside a Flatpak sandbox."""
    return bool(os.environ.get("FLATPAK_ID")) or Path("/.flatpak-info").exists()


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


def _quote_desktop_exec(path: str) -> str:
    """Safely double-quote an executable path for a .desktop Exec= or registry command."""
    if sys.platform == "win32":
        return f'"{path.replace(chr(34), "")}"'
    escaped = (
        path.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("%", "%%")
    )
    return f'"{escaped}"'


def build_launch_command(executable: str | None = None) -> str:
    """Return the shell command used by the OS to launch NVGram."""
    if executable:
        return _quote_desktop_exec(executable)
    if getattr(sys, "frozen", False):
        return _quote_desktop_exec(sys.executable)
    nvgram_bin = os.environ.get("NVGRAM_LINUX_LAUNCHER") or shutil.which("nvgram")
    if nvgram_bin:
        return _quote_desktop_exec(nvgram_bin)
    return f"{_quote_desktop_exec(sys.executable)} -m nvgram"


def _linux_desktop_dir(desktop_dir: Path | None = None) -> Path:
    if desktop_dir is not None:
        return desktop_dir
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "applications"


def _host_mimeapps_path() -> Path:
    """Return the user's host mimeapps.list path (works both natively and in Flatpak)."""
    if is_flatpak():
        return Path.home() / ".config" / "mimeapps.list"
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")
    return base / "mimeapps.list"


def _get_mimeapps_default(mimeapps_path: Path, scheme: str = TG_SCHEME_MIME) -> str:
    """Read the default desktop ID for *scheme* from *mimeapps_path*."""
    try:
        lines = mimeapps_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    in_default = False
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_default = line == "[Default Applications]"
            continue
        if in_default and "=" in line:
            key, val = line.split("=", 1)
            if key.strip() == scheme:
                return val.strip().rstrip(";")
    return ""


def _set_mimeapps_default(
    mimeapps_path: Path,
    desktop_id: str,
    scheme: str = TG_SCHEME_MIME,
) -> bool:
    """Set *scheme*=*desktop_id* under [Default Applications] in *mimeapps_path*."""
    try:
        lines = (
            mimeapps_path.read_text(encoding="utf-8").splitlines()
            if mimeapps_path.exists()
            else []
        )
    except OSError:
        return False

    out: list[str] = []
    in_default = False
    found_section = False
    wrote_key = False
    entry = f"{scheme}={desktop_id}"

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_default and not wrote_key:
                out.append(entry)
                wrote_key = True
            in_default = stripped == "[Default Applications]"
            if in_default:
                found_section = True
            out.append(raw)
            continue
        if in_default and "=" in stripped and not stripped.startswith("#"):
            key, _ = stripped.split("=", 1)
            if key.strip() == scheme:
                if not wrote_key:
                    out.append(entry)
                    wrote_key = True
                continue
        out.append(raw)

    if in_default and not wrote_key:
        out.append(entry)
    elif not found_section:
        if out and out[-1].strip():
            out.append("")
        out.append("[Default Applications]")
        out.append(entry)

    try:
        mimeapps_path.parent.mkdir(parents=True, exist_ok=True)
        mimeapps_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def _desktop_exec_valid(desktop_file: Path) -> bool:
    """Return True if *desktop_file* has an Exec= line pointing to an existing executable."""
    try:
        for raw in desktop_file.read_text(encoding="utf-8").splitlines():
            if raw.startswith("Exec="):
                cmd_str = raw.split("=", 1)[1].strip()
                parts = shlex.split(cmd_str)
                if not parts:
                    return False
                exe = parts[0]
                if os.path.isabs(exe):
                    return Path(exe).exists()
                return shutil.which(exe) is not None
    except (OSError, ValueError):
        return False
    return False


def register_tg_protocol(
    command: str | None = None,
    desktop_dir: Path | None = None,
) -> tuple[bool, str]:
    """Register NVGram as the OS-level handler for tg:// URIs."""
    cmd = build_launch_command(command)

    if sys.platform.startswith("linux"):
        if is_flatpak() and desktop_dir is None:
            mimeapps = _host_mimeapps_path()
            if _set_mimeapps_default(mimeapps, FLATPAK_DESKTOP_ID):
                return True, f"Registered tg:// handler ({FLATPAK_DESKTOP_ID}) in {mimeapps}"
            return (
                False,
                f"Cannot update {mimeapps} from Flatpak sandbox; run on host: "
                f"xdg-mime default {FLATPAK_DESKTOP_ID} {TG_SCHEME_MIME}",
            )

        try:
            apps_dir = _linux_desktop_dir(desktop_dir)
            apps_dir.mkdir(parents=True, exist_ok=True)
            desktop_file = apps_dir / NATIVE_DESKTOP_ID
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=NVGram\n"
                "Comment=Accessible Telegram Desktop Client\n"
                f"Exec={cmd} %u\n"
                f"Icon={FLATPAK_APP_ID}\n"
                "Terminal=false\n"
                "Categories=Network;InstantMessaging;\n"
                f"MimeType={TG_SCHEME_MIME};\n"
                "StartupWMClass=nvgram\n"
                "NoDisplay=true\n"
            )
            desktop_file.write_text(content, encoding="utf-8")

            if desktop_dir is None:
                if shutil.which("xdg-mime"):
                    subprocess.run(
                        ["xdg-mime", "default", NATIVE_DESKTOP_ID, TG_SCHEME_MIME],
                        check=False,
                        capture_output=True,
                    )
                mimeapps = _host_mimeapps_path()
                if _get_mimeapps_default(mimeapps) != NATIVE_DESKTOP_ID:
                    _set_mimeapps_default(mimeapps, NATIVE_DESKTOP_ID)
            if shutil.which("update-desktop-database"):
                subprocess.run(
                    ["update-desktop-database", str(apps_dir)],
                    check=False,
                    capture_output=True,
                )
            return True, f"Registered tg:// handler at {desktop_file}"
        except Exception as err:
            return False, f"Failed to register the Linux tg:// handler. {plain(err)}"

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
            return False, f"Failed to register the Windows tg:// handler. {plain(err)}"

    return False, f"OS protocol registration is not supported on {sys.platform}."


def is_tg_protocol_registered(desktop_dir: Path | None = None) -> bool:
    """Return True if NVGram is currently registered as the tg:// URI handler."""
    if sys.platform.startswith("linux"):
        if is_flatpak() and desktop_dir is None:
            return _get_mimeapps_default(_host_mimeapps_path()) == FLATPAK_DESKTOP_ID

        desktop_file = _linux_desktop_dir(desktop_dir) / NATIVE_DESKTOP_ID
        if not desktop_file.exists() or not _desktop_exec_valid(desktop_file):
            return False
        if desktop_dir is None and shutil.which("xdg-mime"):
            try:
                res = subprocess.run(
                    ["xdg-mime", "query", "default", TG_SCHEME_MIME],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                return res.stdout.strip() == NATIVE_DESKTOP_ID
            except Exception:
                return _get_mimeapps_default(_host_mimeapps_path()) == NATIVE_DESKTOP_ID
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

    def _candidate_socket_paths(self) -> list[Path]:
        """Return IPC socket paths to try, including native/Flatpak peers for standard dirs."""
        paths = [self._sock_path]
        native_dir = Path.home() / ".local" / "share" / "nvgram"
        flatpak_dir = Path.home() / ".var" / "app" / FLATPAK_APP_ID / "data" / "nvgram"
        if self._data_dir in (native_dir, flatpak_dir):
            for peer_dir in (native_dir, flatpak_dir):
                peer_sock = peer_dir / "nvgram.sock"
                if peer_sock not in paths:
                    paths.append(peer_sock)
        return paths

    def try_send(self, urls: list[str], *, focus: bool = True, timeout: float = 1.0, action: str = "") -> bool:
        """Forward *urls* to an already-running instance. Returns True if delivered."""
        if action and (not sys.platform.startswith("linux") or action not in CALL_ACTIONS):
            return False
        payload = json.dumps({"urls": urls, "focus": focus, "action": action}).encode("utf-8") + b"\n"

        if os.name != "nt":
            for sock_path in self._candidate_socket_paths():
                if not sock_path.exists():
                    continue
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.settimeout(timeout)
                        sock.connect(str(sock_path))
                        sock.sendall(payload)
                    return True
                except OSError:
                    continue
            return False

        if not self._port_path.exists():
            return False
        try:
            port = int(self._port_path.read_text(encoding="utf-8").strip())
            if not (1 <= port <= 65535):
                raise ValueError("Port out of range")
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
        self._data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self._data_dir, 0o700)
        except OSError:
            pass

        async def _handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if raw:
                    data = json.loads(raw.decode("utf-8"))
                    if not isinstance(data, dict):
                        return
                    action = data.get("action")
                    if action:
                        if (
                            isinstance(action, str)
                            and sys.platform.startswith("linux")
                            and on_action
                            and action in CALL_ACTIONS
                        ):
                            on_action(action)
                        return
                    raw_urls = data.get("urls", ())
                    if not isinstance(raw_urls, list):
                        return
                    urls = [
                        str(u).strip()
                        for u in raw_urls[:20]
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
