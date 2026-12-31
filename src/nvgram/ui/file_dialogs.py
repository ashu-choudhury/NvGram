"""Portal-aware native file dialogs and sandbox-safe file saving helpers.

On Linux inside Flatpak (or when ``GTK_USE_PORTAL=1``), wxWidgets 3.2's
``wx.FileDialog`` calls ``gtk_file_chooser_dialog_new()`` directly instead of
``gtk_file_chooser_native_new()``. Without ``--filesystem`` permissions, that
dialog only sees the ephemeral Flatpak sandbox tmpfs, so saved files never
appear in the user's real folders.

This module uses GTK3's ``GtkFileChooserNative`` via ``ctypes`` (already
loaded in-process by wxGTK3, with zero PyGObject/``gi`` imports) so GTK routes
file open/save dialogs through ``org.freedesktop.portal.FileChooser`` and
returns writable document-portal FUSE paths mapped to the user's chosen real
host folders.
"""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_GTK_FILE_CHOOSER_ACTION_OPEN = 0
_GTK_FILE_CHOOSER_ACTION_SAVE = 1
_GTK_RESPONSE_ACCEPT = -3
_COPY_CHUNK_SIZE = 1024 * 1024

_native_libs: tuple[Any, Any, Any] | None = None
_native_libs_failed = False


class _GSList(ctypes.Structure):
    pass


_GSList._fields_ = [
    ("data", ctypes.c_void_p),
    ("next", ctypes.POINTER(_GSList)),
]


def is_portal_file_dialog_preferred() -> bool:
    """Return True when GTK's native portal-backed file chooser should be used."""
    if not sys.platform.startswith("linux"):
        return False
    portal_env = os.environ.get("GTK_USE_PORTAL", "").strip().lower()
    if portal_env in ("0", "false", "no", "off"):
        return False
    if portal_env in ("1", "true", "yes", "on"):
        return True
    if os.environ.get("FLATPAK_ID"):
        return True
    return Path("/.flatpak-info").exists()


def sanitize_default_filename(name: str, fallback: str = "download") -> str:
    """Return a single safe filename component suitable for a Save dialog."""
    cleaned = str(name or "").replace("\x00", "").strip()
    # Handle both POSIX and Windows-style separators in incoming TDLib names.
    cleaned = cleaned.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if cleaned in ("", ".", ".."):
        return fallback
    return cleaned


def _load_native_gtk_libs() -> tuple[Any, Any, Any] | None:
    """Load libgtk-3, libgobject-2.0, and libglib-2.0 for GtkFileChooserNative."""
    global _native_libs, _native_libs_failed
    if _native_libs is not None:
        return _native_libs
    if _native_libs_failed or not sys.platform.startswith("linux"):
        return None
    try:
        gtk = ctypes.CDLL("libgtk-3.so.0")
        gobj = ctypes.CDLL("libgobject-2.0.so.0")
        glib = ctypes.CDLL("libglib-2.0.so.0")

        gtk.gtk_window_get_type.restype = ctypes.c_size_t
        gtk.gtk_window_get_type.argtypes = []
        gobj.g_type_check_instance_is_a.restype = ctypes.c_int
        gobj.g_type_check_instance_is_a.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        gobj.g_object_unref.argtypes = [ctypes.c_void_p]

        gtk.gtk_file_chooser_native_new.restype = ctypes.c_void_p
        gtk.gtk_file_chooser_native_new.argtypes = [
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_char_p,
        ]
        gtk.gtk_native_dialog_set_modal.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gtk.gtk_native_dialog_run.restype = ctypes.c_int
        gtk.gtk_native_dialog_run.argtypes = [ctypes.c_void_p]
        gtk.gtk_native_dialog_destroy.argtypes = [ctypes.c_void_p]

        gtk.gtk_file_chooser_set_local_only.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gtk.gtk_file_chooser_set_do_overwrite_confirmation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        gtk.gtk_file_chooser_set_select_multiple.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gtk.gtk_file_chooser_set_current_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        gtk.gtk_file_chooser_get_filename.restype = ctypes.c_void_p
        gtk.gtk_file_chooser_get_filename.argtypes = [ctypes.c_void_p]
        gtk.gtk_file_chooser_get_filenames.restype = ctypes.POINTER(_GSList)
        gtk.gtk_file_chooser_get_filenames.argtypes = [ctypes.c_void_p]

        glib.g_free.argtypes = [ctypes.c_void_p]
        glib.g_slist_free.argtypes = [ctypes.c_void_p]

        _native_libs = (gtk, gobj, glib)
        return _native_libs
    except Exception:
        _native_libs_failed = True
        logger.warning(
            "Could not load GTK3 native file chooser symbols; falling back to wx.FileDialog",
            exc_info=True,
        )
        return None


def _get_parent_gtk_window(parent: Any, gtk: Any, gobj: Any) -> int | None:
    """Return a validated GtkWindow* pointer for *parent*, or None."""
    if parent is None:
        return None
    try:
        import wx

        top = wx.GetTopLevelParent(parent)
        if top is None or not hasattr(top, "GetGtkWidget"):
            return None
        raw = top.GetGtkWidget()
        if not raw:
            return None
        ptr = int(raw)
        if gobj.g_type_check_instance_is_a(ptr, gtk.gtk_window_get_type()):
            return ptr
    except Exception:
        logger.debug("Could not resolve parent GtkWindow for native file dialog", exc_info=True)
    return None


def _run_native_file_chooser(
    parent: Any,
    title: str,
    *,
    action: int,
    accept_label: str,
    default_file: str = "",
    multiple: bool = False,
) -> list[str] | None:
    """Run GtkFileChooserNative and return selected path(s), or None if unavailable.

    Returns ``[]`` when the dialog opened and the user cancelled.
    """
    libs = _load_native_gtk_libs()
    if libs is None:
        return None
    gtk, gobj, glib = libs
    parent_ptr = _get_parent_gtk_window(parent, gtk, gobj)
    dlg = gtk.gtk_file_chooser_native_new(
        title.encode("utf-8"),
        parent_ptr,
        action,
        accept_label.encode("utf-8"),
        b"_Cancel",
    )
    if not dlg:
        logger.warning("gtk_file_chooser_native_new returned NULL; falling back to wx.FileDialog")
        return None
    try:
        gtk.gtk_native_dialog_set_modal(dlg, 1)
        gtk.gtk_file_chooser_set_local_only(dlg, 1)
        if action == _GTK_FILE_CHOOSER_ACTION_SAVE:
            gtk.gtk_file_chooser_set_do_overwrite_confirmation(dlg, 1)
            safe_name = sanitize_default_filename(default_file)
            gtk.gtk_file_chooser_set_current_name(dlg, os.fsencode(safe_name))
        else:
            gtk.gtk_file_chooser_set_select_multiple(dlg, 1 if multiple else 0)

        response = int(gtk.gtk_native_dialog_run(dlg))
        if response != _GTK_RESPONSE_ACCEPT:
            return []

        if multiple and action == _GTK_FILE_CHOOSER_ACTION_OPEN:
            results: list[str] = []
            head = gtk.gtk_file_chooser_get_filenames(dlg)
            try:
                node = head
                while bool(node):
                    data = node.contents.data
                    if data:
                        try:
                            results.append(os.fsdecode(ctypes.string_at(data)))
                        finally:
                            glib.g_free(data)
                    node = node.contents.next
            finally:
                if bool(head):
                    glib.g_slist_free(head)
            return results

        raw_path = gtk.gtk_file_chooser_get_filename(dlg)
        if not raw_path:
            return []
        try:
            return [os.fsdecode(ctypes.string_at(raw_path))]
        finally:
            glib.g_free(raw_path)
    finally:
        gtk.gtk_native_dialog_destroy(dlg)
        gobj.g_object_unref(dlg)


def prompt_save_file(parent: Any, title: str, default_file: str = "") -> str | None:
    """Open a Save File dialog and return the chosen destination path, or None."""
    safe_default = sanitize_default_filename(default_file)
    if is_portal_file_dialog_preferred():
        result = _run_native_file_chooser(
            parent,
            title,
            action=_GTK_FILE_CHOOSER_ACTION_SAVE,
            accept_label="_Save",
            default_file=safe_default,
            multiple=False,
        )
        if result is not None:
            return result[0] if result and result[0] else None

    import wx

    dlg = wx.FileDialog(
        parent,
        title,
        defaultFile=safe_default,
        style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
    )
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        path = dlg.GetPath()
        return path if path else None
    finally:
        dlg.Destroy()


def prompt_open_files(parent: Any, title: str, *, multiple: bool = True) -> list[str]:
    """Open a file picker dialog and return selected paths (empty if cancelled)."""
    if is_portal_file_dialog_preferred():
        result = _run_native_file_chooser(
            parent,
            title,
            action=_GTK_FILE_CHOOSER_ACTION_OPEN,
            accept_label="_Open",
            multiple=multiple,
        )
        if result is not None:
            return [p for p in result if p]

    import wx

    style = wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
    if multiple:
        style |= wx.FD_MULTIPLE
    dlg = wx.FileDialog(parent, title, style=style)
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return []
        if multiple:
            return [p for p in dlg.GetPaths() if p]
        path = dlg.GetPath()
        return [path] if path else []
    finally:
        dlg.Destroy()


def copy_saved_file(src: str | os.PathLike[str], dest: str | os.PathLike[str]) -> int:
    """Copy a downloaded file to *dest* safely (including document-portal FUSE paths).

    Writes bytes directly without ``copystat`` metadata calls (which can fail on
    ``xdg-document-portal`` FUSE mounts or non-POSIX filesystems) and without
    sibling temp files (which the document portal forbids). Verifies the final
    written size matches the source file and returns the byte count written.
    """
    src_path = Path(src)
    dest_str = os.fspath(dest)
    if not dest_str:
        raise ValueError("Destination path is empty.")
    dest_path = Path(dest_str)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source file not found: {src_path}")
    if dest_path.is_dir():
        raise IsADirectoryError(f"Destination is a directory: {dest_path}")

    src_size = src_path.stat().st_size
    if dest_path.exists() and os.path.samefile(src_path, dest_path):
        return src_size

    with src_path.open("rb") as fin, dest_path.open("wb") as fout:
        shutil.copyfileobj(fin, fout, length=_COPY_CHUNK_SIZE)
        fout.flush()
        try:
            os.fsync(fout.fileno())
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EROFS):
                raise

    if not dest_path.is_file():
        raise OSError(f"Saved file could not be verified at destination: {dest_path}")
    dest_size = dest_path.stat().st_size
    if dest_size != src_size:
        raise OSError(
            f"Saved file is incomplete ({dest_size} of {src_size} bytes written)."
        )
    return dest_size
