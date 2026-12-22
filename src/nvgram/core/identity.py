"""Name the process NVGram instead of "Python 3" in a system monitor.

One mechanism only: ``prctl(PR_SET_NAME)``, which sets the kernel's ``comm`` for
the process. That is the name System Monitor, ``top`` and ``ps -o comm`` read, and
it is the thing that was wrong. It is a syscall on a string this process already
owns, so it cannot disturb the interpreter.

Two earlier attempts here are deliberately gone, and both were learned the hard
way in the same hour:

* Rewriting the process command line, so ``ps`` would show the new name, meant
  writing into the argv block the kernel recorded at exec time. That is memory the
  interpreter also owns, and it crashed the application on CPython 3.14 inside the
  Flatpak runtime. If a process title is ever wanted, it belongs behind a real
  library such as setproctitle, which owns that problem properly.
* Importing PyGObject to call ``GLib.set_prgname`` and ``Gdk.set_program_class``
  initialised the GObject type system before wxWidgets initialised its own GTK,
  and the second initialisation aborted the process with "cannot register existing
  type 'gchar'". The window class is set by the desktop file's ``StartupWMClass``
  instead, which is a text file and cannot crash anything.

The rule those two cost: importing a toolkit library from a module that runs
before the application initialises its own toolkit is not a safe place to set
anything. A syscall is safe there. A library init is not.
"""

from __future__ import annotations

import ctypes
import logging
import sys

logger = logging.getLogger(__name__)

#: What the kernel calls the process. The kernel keeps 15 bytes, so this stays short.
PROCESS_NAME = "nvgram"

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


def apply_identity(*, process_name: str = PROCESS_NAME) -> dict[str, bool]:
    """Apply the process name once, and report whether it took effect.

    Idempotent: later calls return the first result and change nothing, so it is
    safe to call from both the entry point and the application object.
    """
    global _applied, _last_result
    if _applied:
        return dict(_last_result)

    _last_result = {"process_name": set_process_name(process_name)}
    _applied = True
    logger.debug("Application identity applied: %s", _last_result)
    return dict(_last_result)


def reset_for_tests() -> None:
    """Forget that identity was applied, so a test can exercise it again."""
    global _applied, _last_result
    _applied = False
    _last_result = {}
