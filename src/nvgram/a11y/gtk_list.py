"""Global GTK3 ATK monkey-patch exposing wx list widgets as AT-SPI 'list' + 'list item'.

Installed once at startup via ``install_global_gtk_list_a11y()``. Automatically
covers every existing and future ``DataViewCtrl``, ``ListBox``, and
``CheckListBox`` on Linux without modifying system/Flatpak wxWidgets binaries.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
import weakref
from typing import Any

logger = logging.getLogger(__name__)

# Escape hatch: NVGRAM_NO_GTK_LIST_A11Y=1 disables the whole ATK list patch, so
# a session can be run with and without it when an accessibility problem needs
# to be attributed to this code or to the toolkit.
_A11Y_DISABLED = os.environ.get("NVGRAM_NO_GTK_LIST_A11Y", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

_libs: tuple[Any, Any, Any, int, int, int] | None = None
_libs_failed = False
_installed = False

# Rows are only given accessibles when GTK materialises them, which happens as
# the user moves through the list. Re-applying the roles on movement keeps new
# rows in the same shape as the first page, without walking the tree on every
# single keypress.
_ROLE_REFRESH_S = 0.25
_model_views: weakref.WeakKeyDictionary[Any, weakref.WeakSet[Any]] = (
    weakref.WeakKeyDictionary()
)


def _load_atk_libs() -> tuple[Any, Any, Any, int, int, int] | None:
    global _libs, _libs_failed
    if _libs is not None:
        return _libs
    if _libs_failed or not sys.platform.startswith("linux"):
        return None
    try:
        gobj = ctypes.CDLL("libgobject-2.0.so.0")
        gtk = ctypes.CDLL("libgtk-3.so.0")
        atk = ctypes.CDLL("libatk-1.0.so.0")

        gobj.g_type_name_from_instance.restype = ctypes.c_char_p
        gobj.g_type_name_from_instance.argtypes = [ctypes.c_void_p]
        gobj.g_object_unref.argtypes = [ctypes.c_void_p]
        gtk.gtk_bin_get_child.restype = ctypes.c_void_p
        gtk.gtk_bin_get_child.argtypes = [ctypes.c_void_p]
        gtk.gtk_widget_get_accessible.restype = ctypes.c_void_p
        gtk.gtk_widget_get_accessible.argtypes = [ctypes.c_void_p]
        atk.atk_object_set_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        atk.atk_object_set_role.argtypes = [ctypes.c_void_p, ctypes.c_int]
        atk.atk_object_get_role.restype = ctypes.c_int
        atk.atk_object_get_role.argtypes = [ctypes.c_void_p]
        atk.atk_role_for_name.restype = ctypes.c_int
        atk.atk_role_for_name.argtypes = [ctypes.c_char_p]
        atk.atk_object_get_n_accessible_children.restype = ctypes.c_int
        atk.atk_object_get_n_accessible_children.argtypes = [ctypes.c_void_p]
        atk.atk_object_ref_accessible_child.restype = ctypes.c_void_p
        atk.atk_object_ref_accessible_child.argtypes = [ctypes.c_void_p, ctypes.c_int]

        role_list = int(atk.atk_role_for_name(b"list"))
        role_list_item = int(atk.atk_role_for_name(b"list item"))
        role_table_cell = int(atk.atk_role_for_name(b"table cell"))

        _libs = (gobj, gtk, atk, role_list, role_list_item, role_table_cell)
        return _libs
    except Exception:
        _libs_failed = True
        logger.debug("Could not load GTK/ATK libraries for list role override", exc_info=True)
        return None


_cursor_libs: tuple[Any, Any] | None = None
_cursor_failed = False


def _load_cursor_libs() -> tuple[Any, Any] | None:
    """libgobject + libgtk with the cursor calls bound, or None."""
    global _cursor_libs, _cursor_failed
    if _cursor_libs is not None:
        return _cursor_libs
    if _cursor_failed or not sys.platform.startswith("linux"):
        return None
    try:
        gobj = ctypes.CDLL("libgobject-2.0.so.0")
        gtk = ctypes.CDLL("libgtk-3.so.0")
        gobj.g_type_name_from_instance.restype = ctypes.c_char_p
        gobj.g_type_name_from_instance.argtypes = [ctypes.c_void_p]
        gtk.gtk_bin_get_child.restype = ctypes.c_void_p
        gtk.gtk_bin_get_child.argtypes = [ctypes.c_void_p]
        gtk.gtk_tree_path_new_from_string.restype = ctypes.c_void_p
        gtk.gtk_tree_path_new_from_string.argtypes = [ctypes.c_char_p]
        gtk.gtk_tree_path_free.argtypes = [ctypes.c_void_p]
        gtk.gtk_tree_view_set_cursor.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        _cursor_libs = (gobj, gtk)
        return _cursor_libs
    except Exception:
        _cursor_failed = True
        logger.debug("Could not load GTK for the list cursor", exc_info=True)
        return None


def move_list_cursor(ctrl: Any, row: int) -> bool:
    """Put the GtkTreeView keyboard cursor on *row*, not just the selection.

    wxDataViewCtrl's SetCurrentItem and Select move wx's own current row and the
    GTK selection, but leave GtkTreeView's cursor where it was. The cursor is
    what a screen reader follows, so a programmatic jump announced the new row
    while the cursor stayed behind and the next arrow key carried on from the
    old place. Returns whether the cursor was moved.
    """
    if row < 0 or not hasattr(ctrl, "GetGtkWidget"):
        return False
    libs = _load_cursor_libs()
    if libs is None:
        return False
    gobj, gtk = libs
    try:
        ptr = ctrl.GetGtkWidget()
        if not ptr:
            return False
        target = int(ptr)
        name = gobj.g_type_name_from_instance(target)
        if name and b"TreeView" not in name:
            child = gtk.gtk_bin_get_child(target)
            if not child:
                return False
            target = int(child)
            name = gobj.g_type_name_from_instance(target)
        if not name or b"TreeView" not in name:
            return False
        path = gtk.gtk_tree_path_new_from_string(str(int(row)).encode("ascii"))
        if not path:
            return False
        try:
            gtk.gtk_tree_view_set_cursor(target, path, None, 0)
        finally:
            gtk.gtk_tree_path_free(path)
        return True
    except Exception:
        logger.debug("Failed to move the list cursor to row %s", row, exc_info=True)
        return False


def _relabel_cells_to_list_items(
    gobj: Any,
    atk: Any,
    acc: int,
    role_list_item: int,
    role_table_cell: int,
    around_row: int | None = None,
) -> None:
    """Convert visible/nearby ATK_ROLE_TABLE_CELL children into ATK_ROLE_LIST_ITEM."""
    if not role_list_item or not role_table_cell:
        return
    n = int(atk.atk_object_get_n_accessible_children(acc))
    if n <= 0:
        return
    if n <= 300:
        indices = range(n)
    else:
        idx_set: set[int] = set(range(min(n, 30)))
        idx_set.update(range(max(0, n - 30), n))
        if around_row is not None and 0 <= around_row < n:
            idx_set.update(range(max(0, around_row - 50), min(n, around_row + 50)))
        indices = sorted(idx_set)

    for i in indices:
        ch = atk.atk_object_ref_accessible_child(acc, i)
        if not ch:
            continue
        try:
            if atk.atk_object_get_role(ch) == role_table_cell:
                atk.atk_object_set_role(ch, role_list_item)
        finally:
            gobj.g_object_unref(ch)


def refresh_due(last_at: float, now: float) -> bool:
    """Whether enough time has passed to re-walk the accessibles."""
    return now - last_at >= _ROLE_REFRESH_S


def apply_gtk_list_a11y(
    ctrl: Any, name: str | None = None, *, around_row: int | None = None
) -> bool:
    """Lock a wxGTK3 DataViewCtrl / ListBox / CheckListBox inner GtkTreeView to 'list' + 'list item'."""
    if _A11Y_DISABLED or not hasattr(ctrl, "GetGtkWidget"):
        return False
    libs = _load_atk_libs()
    if libs is None:
        return False
    gobj, gtk, atk, role_list, role_list_item, role_table_cell = libs
    try:
        sw_ptr = ctrl.GetGtkWidget()
        if not sw_ptr:
            return False
        target = int(sw_ptr)
        tname = gobj.g_type_name_from_instance(target)
        if tname == b"GtkScrolledWindow":
            child = gtk.gtk_bin_get_child(target)
            if child:
                target = int(child)
                tname = gobj.g_type_name_from_instance(target)
        if not tname or b"TreeView" not in tname:
            return False
        acc = gtk.gtk_widget_get_accessible(target)
        if not acc:
            return False
        if name is None and hasattr(ctrl, "GetName"):
            name = ctrl.GetName()
        if name:
            atk.atk_object_set_name(acc, name.encode("utf-8"))
        if role_list:
            atk.atk_object_set_role(acc, role_list)
        if around_row is None and hasattr(ctrl, "get_selected_index"):
            try:
                sel = ctrl.get_selected_index()
                if isinstance(sel, int) and sel >= 0:
                    around_row = sel
            except Exception:
                pass
        _relabel_cells_to_list_items(
            gobj, atk, int(acc), role_list_item, role_table_cell, around_row=around_row
        )
        return True
    except Exception:
        logger.debug("Failed to apply ATK list role on %s", name, exc_info=True)
        return False


def _attach_list_a11y_hooks(ctrl: Any) -> None:
    if getattr(ctrl, "_nvgram_list_a11y_bound", False):
        return
    ctrl._nvgram_list_a11y_bound = True
    try:
        import wx
        import wx.dataview as dv

        def _on_show(event: wx.ShowEvent) -> None:
            if event.IsShown() and ctrl:
                apply_gtk_list_a11y(ctrl)
            event.Skip()

        # A model Reset re-applies the roles, but rows that GTK materialises
        # later, as the user scrolls through what a page just added, have never
        # been seen. Movement re-applies them, throttled, so a burst of keypresses
        # costs one walk rather than one per key.
        last = {"at": 0.0}

        def _on_activity(event: Any) -> None:
            now = time.monotonic()
            if ctrl and refresh_due(last["at"], now):
                last["at"] = now
                apply_gtk_list_a11y(ctrl)
            event.Skip()

        ctrl.Bind(wx.EVT_SHOW, _on_show)
        ctrl.Bind(wx.EVT_MOUSEWHEEL, _on_activity)
        if isinstance(ctrl, dv.DataViewCtrl):
            ctrl.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, _on_activity)
        else:
            ctrl.Bind(wx.EVT_LISTBOX, _on_activity)
        wx.CallAfter(lambda: ctrl and apply_gtk_list_a11y(ctrl))
    except Exception:
        pass


def _refresh_model_views(model: Any) -> None:
    views = _model_views.get(model)
    if not views:
        return
    for ctrl in list(views):
        if ctrl:
            apply_gtk_list_a11y(ctrl)


def install_global_gtk_list_a11y() -> None:
    """Patch wx DataViewCtrl, DataViewVirtualListModel, ListBox, and CheckListBox globally on Linux."""
    global _installed
    if _installed or not sys.platform.startswith("linux"):
        return
    if _A11Y_DISABLED:
        logger.warning("NVGRAM_NO_GTK_LIST_A11Y is set: GTK list accessibility patch disabled")
        _installed = True
        return
    _installed = True
    try:
        import wx
        import wx.dataview as dv

        for cls in (dv.DataViewCtrl, wx.ListBox, wx.CheckListBox):
            orig_init = cls.__init__
            orig_set_name = cls.SetName

            def _make_init(orig: Any) -> Any:
                def _wrapped_init(self: Any, *args: Any, **kwargs: Any) -> None:
                    orig(self, *args, **kwargs)
                    apply_gtk_list_a11y(self)
                    _attach_list_a11y_hooks(self)

                return _wrapped_init

            def _make_set_name(orig: Any) -> Any:
                def _wrapped_set_name(self: Any, name: str) -> None:
                    orig(self, name)
                    apply_gtk_list_a11y(self, name)

                return _wrapped_set_name

            cls.__init__ = _make_init(orig_init)
            cls.SetName = _make_set_name(orig_set_name)

        orig_assoc = dv.DataViewCtrl.AssociateModel

        def _wrapped_assoc(self: Any, model: Any) -> Any:
            res = orig_assoc(self, model)
            if model is not None:
                try:
                    views = _model_views.setdefault(model, weakref.WeakSet())
                    views.add(self)
                except TypeError:
                    pass
            apply_gtk_list_a11y(self)
            _attach_list_a11y_hooks(self)
            return res

        dv.DataViewCtrl.AssociateModel = _wrapped_assoc

        orig_append_text = dv.DataViewCtrl.AppendTextColumn

        def _wrapped_append_text(self: Any, label: str, *args: Any, **kwargs: Any) -> Any:
            if self.HasFlag(dv.DV_NO_HEADER):
                label = ""
            col = orig_append_text(self, label, *args, **kwargs)
            apply_gtk_list_a11y(self)
            return col

        dv.DataViewCtrl.AppendTextColumn = _wrapped_append_text

        orig_reset = dv.DataViewVirtualListModel.Reset

        def _wrapped_reset(self: Any, new_size: int) -> Any:
            res = orig_reset(self, new_size)
            _refresh_model_views(self)
            return res

        dv.DataViewVirtualListModel.Reset = _wrapped_reset

        # A row that arrives live is appended, not reset, so it was the one case
        # that never got its list role: the screen reader met a table cell with
        # nothing readable behind it ("unavailable") until the next movement
        # happened to trigger a refresh.
        orig_row_appended = dv.DataViewVirtualListModel.RowAppended
        orig_row_deleted = dv.DataViewVirtualListModel.RowDeleted

        def _wrapped_row_appended(self: Any, *args: Any) -> Any:
            res = orig_row_appended(self, *args)
            _refresh_model_views(self)
            return res

        def _wrapped_row_deleted(self: Any, *args: Any) -> Any:
            res = orig_row_deleted(self, *args)
            _refresh_model_views(self)
            return res

        dv.DataViewVirtualListModel.RowAppended = _wrapped_row_appended
        dv.DataViewVirtualListModel.RowDeleted = _wrapped_row_deleted
    except Exception:
        logger.debug("Could not install global GTK list role patch", exc_info=True)
