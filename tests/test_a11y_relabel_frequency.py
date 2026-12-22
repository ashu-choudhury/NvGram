"""The ATK role patch runs on page changes, not on every arrow key."""

from __future__ import annotations

import time

import pytest

wx = pytest.importorskip("wx")

import wx.dataview as dv

import nvgram.a11y.gtk_list as gtk_list

_APP: wx.App | None = None


def _app() -> wx.App:
    global _APP
    if _APP is None:
        try:
            _APP = wx.App(False)
        except Exception as err:
            pytest.skip(f"wx cannot start here: {err}")
    return _APP


def _pump() -> None:
    for _ in range(10):
        wx.Yield()
        time.sleep(0.01)


class _Model(dv.DataViewVirtualListModel):
    def __init__(self, n: int) -> None:
        super().__init__(n)
        self.rows = [f"row {i}" for i in range(n)]

    def GetValueByRow(self, row, col):
        return self.rows[row]


def test_a_selection_change_does_not_reapply_the_roles(monkeypatch) -> None:
    _app()
    calls: list[int] = []
    original = gtk_list._relabel_cells_to_list_items
    monkeypatch.setattr(
        gtk_list, "_relabel_cells_to_list_items", lambda *a, **k: calls.append(1) or original(*a, **k)
    )

    gtk_list.install_global_gtk_list_a11y()

    frame = wx.Frame(None)
    ctrl = dv.DataViewCtrl(frame, style=dv.DV_SINGLE | dv.DV_NO_HEADER)
    model = _Model(50)
    ctrl.AssociateModel(model)
    ctrl.AppendTextColumn("", 0, width=300)
    frame.Show()
    _pump()
    try:
        before = len(calls)
        ctrl.Select(model.GetItem(5))
        _pump()
        assert len(calls) == before, "a selection change must not re-walk the accessibles"

        model.Reset(40)
        _pump()
        assert len(calls) > before, "a page change still re-applies the roles"
    finally:
        frame.Destroy()
        _pump()
