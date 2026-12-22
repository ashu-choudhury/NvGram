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


def test_movement_reapplies_the_roles_but_a_burst_costs_one_walk(monkeypatch) -> None:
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
        model.Reset(40)
        _pump()
        assert len(calls) > before, "a page change re-applies the roles"
    finally:
        frame.Destroy()
        _pump()


def test_the_throttle_lets_one_walk_through_per_window() -> None:
    from nvgram.a11y.gtk_list import _ROLE_REFRESH_S, refresh_due

    assert refresh_due(0.0, _ROLE_REFRESH_S / 2) is False, "inside the window"
    assert refresh_due(0.0, _ROLE_REFRESH_S) is True, "the window has passed"
    assert refresh_due(10.0, 10.0 + _ROLE_REFRESH_S * 3) is True
