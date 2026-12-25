"""Accessible Contacts & New Chat dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx
import wx.dataview as dv

from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import format_user_status


class _ContactsModel(dv.DataViewVirtualListModel):
    def __init__(self) -> None:
        super().__init__(0)
        self.rows: list[tuple[int, str]] = []

    def GetColumnCount(self) -> int:  # noqa: N802
        return 1

    def GetColumnType(self, col: int) -> str:  # noqa: N802
        return "string"

    def GetValueByRow(self, row: int, col: int) -> str:  # noqa: N802
        return self.rows[row][1] if 0 <= row < len(self.rows) else ""

    def set_rows(self, rows: list[tuple[int, str]]) -> None:
        self.rows = rows
        self.Reset(len(rows))


class ContactsDialog(wx.Dialog):
    """Searchable Telegram Contacts list with Open Chat, Add, and Delete actions."""

    def __init__(
        self,
        parent: wx.Window,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_open_chat: Callable[[int], None],
    ) -> None:
        super().__init__(parent, title="Contacts", size=(500, 440))
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._on_open_chat = on_open_chat
        self._all_users: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)

        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_row.Add(wx.StaticText(self, label="&Filter:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._filter_ctrl = wx.TextCtrl(self)
        self._filter_ctrl.SetName("Filter contacts")
        self._filter_ctrl.SetHint("Type name, username, or phone...")
        search_row.Add(self._filter_ctrl, 1)
        root.Add(search_row, 0, wx.ALL | wx.EXPAND, 8)

        self._list = dv.DataViewCtrl(self, style=dv.DV_SINGLE | dv.DV_NO_HEADER)
        self._list.SetName("Contacts")
        self._model = _ContactsModel()
        self._list.AssociateModel(self._model)
        self._col = self._list.AppendTextColumn("Contact", 0, width=460)
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        open_btn = wx.Button(self, label="Open Chat")
        add_btn = wx.Button(self, label="Add Contact...")
        del_btn = wx.Button(self, label="Remove")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)
        btn_row.Add(open_btn, 0, wx.RIGHT, 6)
        btn_row.Add(add_btn, 0, wx.RIGHT, 6)
        btn_row.Add(del_btn, 0)
        btn_row.AddStretchSpacer()
        btn_row.Add(close_btn, 0)
        root.Add(btn_row, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)

        self._filter_ctrl.Bind(wx.EVT_TEXT, lambda _e: self._apply_filter())
        self._filter_ctrl.Bind(wx.EVT_KEY_DOWN, self._on_filter_key)
        self._list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, lambda _e: self._open_selected())
        self._list.Bind(wx.EVT_SIZE, self._on_resize)
        open_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_selected())
        add_btn.Bind(wx.EVT_BUTTON, self._on_add)
        del_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._run_async(self._load_contacts())
        self._filter_ctrl.SetFocus()

    def _on_resize(self, event: wx.SizeEvent) -> None:
        self._col.SetWidth(max(200, self._list.GetClientSize().width - 24))
        event.Skip()

    def _on_filter_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_DOWN and self._model.rows:
            self._list.SetFocus()
            self._list.Select(self._model.GetItem(0))
            return
        event.Skip()

    async def _load_contacts(self) -> None:
        try:
            users = await self._chat_svc.get_contacts()
            wx.CallAfter(self._set_contacts, users)
        except Exception:
            pass

    def _set_contacts(self, users: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._all_users = sorted(
            users,
            key=lambda u: f"{u.get('first_name', '')} {u.get('last_name', '')}".strip().lower(),
        )
        self._apply_filter()

    def _apply_filter(self) -> None:
        q = self._filter_ctrl.GetValue().strip().lower()
        rows: list[tuple[int, str]] = []
        for u in self._all_users:
            name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or f"User {u['id']}"
            uname = u.get("usernames", {}).get("editable_username", "")
            phone = u.get("phone_number", "")
            hay = f"{name} @{uname} {phone}".lower()
            if q and q not in hay:
                continue
            status = format_user_status(u.get("status"))
            parts = [name]
            if uname:
                parts.append(f"@{uname}")
            parts.append(status)
            rows.append((int(u["id"]), " — ".join(parts)))
        self._model.set_rows(rows)

    def _selected_user_id(self) -> int | None:
        item = self._list.GetSelection()
        if not item.IsOk():
            return None
        row = self._model.GetRow(item)
        if 0 <= row < len(self._model.rows):
            return self._model.rows[row][0]
        return None

    def _open_selected(self) -> None:
        uid = self._selected_user_id()
        if uid is not None:
            self._run_async(self._open_private(uid))

    async def _open_private(self, user_id: int) -> None:
        try:
            chat = await self._chat_svc.open_or_create_private_chat(user_id)
            cid = int(chat.get("id", 0))
            if cid:
                wx.CallAfter(self._finish_open, cid)
        except Exception as exc:
            wx.CallAfter(self._show_error, f"Could not open chat: {exc}")

    def _finish_open(self, chat_id: int) -> None:
        if not self or self.IsBeingDeleted():
            return
        self.EndModal(wx.ID_OK)
        self._on_open_chat(chat_id)

    def _show_error(self, message: str) -> None:
        if self and not self.IsBeingDeleted():
            wx.MessageBox(message, "Contacts", wx.OK | wx.ICON_ERROR, self)

    def _on_add(self, _event: wx.CommandEvent) -> None:
        dlg = wx.Dialog(self, title="Add Contact", size=(360, 220))
        s = wx.FlexGridSizer(3, 2, 8, 8)
        s.AddGrowableCol(1, 1)
        s.Add(wx.StaticText(dlg, label="&Phone (+...):"), 0, wx.ALIGN_CENTER_VERTICAL)
        phone_c = wx.TextCtrl(dlg)
        s.Add(phone_c, 1, wx.EXPAND)
        s.Add(wx.StaticText(dlg, label="&First Name:"), 0, wx.ALIGN_CENTER_VERTICAL)
        fn_c = wx.TextCtrl(dlg)
        s.Add(fn_c, 1, wx.EXPAND)
        s.Add(wx.StaticText(dlg, label="&Last Name:"), 0, wx.ALIGN_CENTER_VERTICAL)
        ln_c = wx.TextCtrl(dlg)
        s.Add(ln_c, 1, wx.EXPAND)

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(s, 1, wx.ALL | wx.EXPAND, 12)
        btns = dlg.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns:
            root.Add(btns, 0, wx.ALL | wx.EXPAND, 8)
        dlg.SetSizer(root)

        if dlg.ShowModal() == wx.ID_OK:
            phone = phone_c.GetValue().strip()
            fn = fn_c.GetValue().strip()
            ln = ln_c.GetValue().strip()
            if phone and fn:
                self._run_async(self._add_and_reload(phone, fn, ln))
        dlg.Destroy()

    async def _add_and_reload(self, phone: str, fn: str, ln: str) -> None:
        try:
            await self._chat_svc.add_contact(phone, fn, ln)
            await self._load_contacts()
        except Exception as exc:
            wx.CallAfter(self._show_error, f"Could not add contact: {exc}")

    def _on_delete(self, _event: wx.CommandEvent) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        if (
            wx.MessageBox(
                "Remove this contact?",
                "Remove Contact",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._del_and_reload(uid))

    async def _del_and_reload(self, uid: int) -> None:
        try:
            await self._chat_svc.remove_contacts([uid])
            await self._load_contacts()
        except Exception as exc:
            wx.CallAfter(self._show_error, f"Could not remove contact: {exc}")
