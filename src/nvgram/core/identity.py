"""Make the process show up as NVGram rather than as "Python 3".

Two mechanisms, both of them ordinary library calls that cannot corrupt the
running process:

1. The kernel's ``comm`` for the process, which is what system monitors and
   ``top`` read. Set with ``prctl(PR_SET_NAME)``, truncated to the 15 bytes the
   kernel keeps.
2. The desktop identity, ``WM_CLASS`` and the ``StartupWMClass`` in the
   ``.desktop`` file, which is what GNOME uses to group a window with its
   launcher icon. Set through GLib and GDK before wxWidgets starts.

Rewriting the process command line by hand, to change what ``ps`` shows, is
deliberately not done here. That means writing into the argv block the kernel
recorded at exec time, which is memory the interpreter also owns; it crashed the
application on CPython 3.14 inside the Flatpak runtime. A process title is not
worth an unreliable write into process memory. If it is ever wanted, it belongs
behind a real library such as setproctitle, which owns that problem properly.

Everything here is best effort and platform guarded: an unsupported platform or a
missing library returns False and NVGram carries on unchanged.
"""

from __future__ import annotations

import ctypes
import logging
import sys

logger = logging.getLogger(__name__)

#: What the user sees in the window title, the application menu and the About box.
APP_NAME = "NVGram"

#: What the kernel calls the process. The kernel keeps 15 bytes, so this stays short.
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

    This is the name a system monitor shows, and the one that reads "Python 3"
    when the process was started from the interpreter. It is a single syscall on
    a string this process already owns.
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
    """Apply both identity layers once, and report which ones took effect.

    Idempotent: later calls return the first result and change nothing, so it is
    safe to call from both the entry point and the application object.
    """
    global _applied, _last_result
    if _applied:
        return dict(_last_result)

    _last_result = {
        "process_name": set_process_name(process_name),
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
