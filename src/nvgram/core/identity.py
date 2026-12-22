"""Make the process show up as NVGram rather than as "Python 3".

Three separate mechanisms decide what an application is called, and fixing one
of them is why this usually stays half done:

1. The kernel's ``comm`` for the process, which is what system monitors and
   ``top`` read. Set with ``prctl(PR_SET_NAME)``, truncated to the 15 bytes the
   kernel keeps.
2. The command line, which is what ``ps`` reads. The kernel keeps the original
   argv block in the process's own memory, so it is rewritten in place.
3. The desktop identity, ``WM_CLASS`` and the ``StartupWMClass`` in the
   ``.desktop`` file, which is what GNOME uses to group a window with its
   launcher icon. Set through GLib and GDK before wxWidgets starts.

Everything here is best effort and platform guarded: an unsupported platform, a
missing library or an unexpected ``/proc`` layout returns False and NVGram carries
on unchanged.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

#: What the user sees in the window title, the application menu and the About box.
APP_NAME = "NVGram"

#: What the kernel, ``ps`` and the desktop file call the process. The kernel keeps
#: 15 bytes, so this must stay short.
PROCESS_NAME = "nvgram"

#: The window class GNOME matches against ``StartupWMClass``. It is the Flatpak
#: application id, so the sandboxed app and the plain build agree, and the window
#: groups with its launcher icon in both.
WM_CLASS = "in.ashuchoudhury.nvgram"

#: The kernel's limit for ``comm``, in bytes, excluding the terminating NUL.
PROCESS_NAME_MAX = 15

_PR_SET_NAME = 15

_applied = False
_last_result: dict[str, bool] = {}


def set_process_name(name: str = PROCESS_NAME) -> bool:
    """Set the kernel's ``comm`` for the calling thread. Linux only, never raises.

    This is the name a system monitor shows, and the one that currently reads
    "Python 3" because the process was started from the interpreter.
    """
    if not sys.platform.startswith("linux"):
        return False
    short = name.encode("utf-8", "replace")[:PROCESS_NAME_MAX]
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        result = libc.prctl(_PR_SET_NAME, ctypes.c_char_p(short), 0, 0, 0)
    except Exception:
        logger.debug("prctl(PR_SET_NAME) is unavailable", exc_info=True)
        return False
    if result != 0:
        logger.debug("prctl(PR_SET_NAME) returned %s", result)
        return False
    return True


def set_command_line(name: str = PROCESS_NAME) -> bool:
    """Rewrite the process command line in place, so ``ps`` shows the new name.

    The kernel records where the original argv block lives (``arg_start`` and
    ``arg_end`` in ``/proc/self/stat``), and that memory belongs to the process.
    Before writing anything the block is compared byte for byte with
    ``/proc/self/cmdline``, so this only ever overwrites memory that provably
    holds our own argv. Python's ``sys.argv`` is unaffected, because it is a list
    of separate strings built at startup, so argument parsing keeps working.
    """
    if not sys.platform.startswith("linux"):
        return False
    payload = name.encode("utf-8", "replace")
    try:
        bounds = _argv_bounds(Path("/proc/self/stat").read_bytes())
        if bounds is None:
            return False
        start, end = bounds
        size = end - start
        if size < len(payload) + 1:
            return False
        if ctypes.string_at(start, size) != Path("/proc/self/cmdline").read_bytes():
            logger.debug("argv block does not match /proc/self/cmdline; not rewriting it")
            return False
        block = payload + b"\0" * (size - len(payload))
        ctypes.memmove(start, block, size)
    except Exception:
        logger.debug("Could not rewrite the process command line", exc_info=True)
        return False
    if sys.argv:
        sys.argv[0] = name
    return True


def _argv_bounds(stat: bytes) -> tuple[int, int] | None:
    """Return ``(arg_start, arg_end)`` from ``/proc/<pid>/stat``.

    The second field is the command name in parentheses and may itself contain
    spaces or parentheses, so parsing starts after the last ``)``. Counting from
    there, ``arg_start`` is field 48 and ``arg_end`` field 49, which are indexes
    45 and 46 of the remainder.
    """
    try:
        text = stat.decode("latin-1")
        rest = text[text.rindex(")") + 2 :].split()
        start = int(rest[45])
        end = int(rest[46])
    except (ValueError, IndexError):
        return None
    if start <= 0 or end <= start:
        return None
    return start, end


def set_desktop_identity(
    *,
    app_name: str = APP_NAME,
    wm_class: str = WM_CLASS,
    process_name: str = PROCESS_NAME,
) -> bool:
    """Set the GTK program name, application name and window class.

    Must run before the wx application object is constructed, because GTK reads
    these once when it initialises. A missing PyGObject or a GTK build without
    ``Gdk.set_program_class`` is not an error.
    """
    try:
        import gi
    except Exception:
        return False

    changed = False
    try:
        from gi.repository import GLib

        GLib.set_prgname(process_name)
        GLib.set_application_name(app_name)
        changed = True
    except Exception:
        logger.debug("GLib program name could not be set", exc_info=True)

    try:
        try:
            gi.require_version("Gdk", "3.0")
        except Exception:
            pass
        from gi.repository import Gdk

        setter = getattr(Gdk, "set_program_class", None)
        if callable(setter):
            setter(wm_class)
            changed = True
    except Exception:
        logger.debug("Gdk program class could not be set", exc_info=True)
    return changed


def apply_identity(
    *,
    app_name: str = APP_NAME,
    process_name: str = PROCESS_NAME,
    wm_class: str = WM_CLASS,
) -> dict[str, bool]:
    """Apply all three identity layers once, and report which ones took effect.

    Idempotent: later calls return the first result and change nothing, so it is
    safe to call from both the entry point and the application object.
    """
    global _applied, _last_result
    if _applied:
        return dict(_last_result)

    _last_result = {
        "process_name": set_process_name(process_name),
        "command_line": set_command_line(process_name),
        "desktop": set_desktop_identity(
            app_name=app_name, wm_class=wm_class, process_name=process_name
        ),
    }
    _applied = True
    logger.debug("Application identity applied: %s", _last_result)
    return dict(_last_result)


def reset_for_tests() -> None:
    """Forget that identity was applied, so a test can exercise it again."""
    global _applied, _last_result
    _applied = False
    _last_result = {}
