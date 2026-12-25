"""Accessible Chat Folders Manager dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService


def extract_folder_title(folder: dict[str, Any]) -> str:
    """Extract plain folder title from TDLib chatFolder / chatFolderInfo."""
    name = folder.get("name") or folder.get("title")
    if isinstance(name, dict):
        return str(name.get("text", {}).get("text", "") or "Folder")
    return str(name or "Folder")


class FolderManagerDialog(wx.Dialog):
    """Create, edit, and delete Telegram Chat Folders."""

    def __init__(
        self,
        parent: wx.Window,
        client: ClientService,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(parent, title="Manage Chat Folders", size=(460, 360))
        self._client = client
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._folders: list[dict[str, Any]] = list(client.chat_folders)

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Chat Folders")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        new_btn = wx.Button(self, label="New Folder...")
        del_btn = wx.Button(self, label="Delete Selected")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)
        row.Add(new_btn, 0, wx.RIGHT, 8)
        row.Add(del_btn, 0)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        new_btn.Bind(wx.EVT_BUTTON, self._on_new)
        del_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._refresh_list()

    def _refresh_list(self) -> None:
        self._list.Clear()
        for f in self._folders:
            self._list.Append(extract_folder_title(f))

    def _on_new(self, _event: wx.CommandEvent) -> None:
        dlg = wx.Dialog(self, title="New Chat Folder", size=(380, 340))
        root = wx.BoxSizer(wx.VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(dlg, label="&Folder Name:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        title_ctrl = wx.TextCtrl(dlg)
        row.Add(title_ctrl, 1)
        root.Add(row, 0, wx.ALL | wx.EXPAND, 10)

        cb_contacts = wx.CheckBox(dlg, label="Include &Contacts")
        cb_non_contacts = wx.CheckBox(dlg, label="Include &Non-Contacts")
        cb_groups = wx.CheckBox(dlg, label="Include &Groups")
        cb_channels = wx.CheckBox(dlg, label="Include C&hannels")
        cb_bots = wx.CheckBox(dlg, label="Include &Bots")
        cb_excl_read = wx.CheckBox(dlg, label="Exclude &Read Chats")
        cb_excl_muted = wx.CheckBox(dlg, label="Exclude &Muted Chats")
        for cb in (
            cb_contacts,
            cb_non_contacts,
            cb_groups,
            cb_channels,
            cb_bots,
            cb_excl_read,
            cb_excl_muted,
        ):
            root.Add(cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        btns = dlg.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns:
            root.Add(btns, 0, wx.ALL | wx.EXPAND, 8)
        dlg.SetSizer(root)

        if dlg.ShowModal() == wx.ID_OK:
            title = title_ctrl.GetValue().strip()
            if title:
                self._run_async(
                    self._create_and_refresh(
                        title,
                        include_contacts=cb_contacts.GetValue(),
                        include_non_contacts=cb_non_contacts.GetValue(),
                        include_groups=cb_groups.GetValue(),
                        include_channels=cb_channels.GetValue(),
                        include_bots=cb_bots.GetValue(),
                        exclude_read=cb_excl_read.GetValue(),
                        exclude_muted=cb_excl_muted.GetValue(),
                    )
                )
        dlg.Destroy()

    async def _create_and_refresh(self, title: str, **flags: bool) -> None:
        try:
            await self._chat_svc.create_chat_folder(title, [], **flags)
            folders = await self._chat_svc.get_chat_folders()
            self._client.chat_folders = folders
            wx.CallAfter(self._apply_folders, folders)
        except Exception as exc:
            wx.CallAfter(self._show_error, f"Could not create folder: {exc}")

    def _show_error(self, message: str) -> None:
        if self and not self.IsBeingDeleted():
            wx.MessageBox(message, "Chat Folders", wx.OK | wx.ICON_ERROR, self)

    def _apply_folders(self, folders: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._folders = folders
        self._refresh_list()

    def _on_delete(self, _event: wx.CommandEvent) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._folders):
            folder = self._folders[idx]
            fid = int(folder.get("id", 0))
            if fid:
                name = extract_folder_title(folder)
                if (
                    wx.MessageBox(
                        f"Delete folder '{name}'?",
                        "Delete Folder",
                        wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                        self,
                    )
                    != wx.YES
                ):
                    return
                self._run_async(self._delete_and_refresh(fid))

    async def _delete_and_refresh(self, folder_id: int) -> None:
        try:
            await self._chat_svc.delete_chat_folder(folder_id)
            self._folders = [f for f in self._folders if int(f.get("id", 0)) != folder_id]
            self._client.chat_folders = list(self._folders)
            wx.CallAfter(self._apply_folders, list(self._folders))
        except Exception as exc:
            wx.CallAfter(self._show_error, f"Could not delete folder: {exc}")
