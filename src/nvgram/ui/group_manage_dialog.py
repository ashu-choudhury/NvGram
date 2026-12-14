"""Accessible Pinned Messages & Group/Channel Management dialogs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.chat_service import ChatService
from nvgram.ui.message_formatting import format_message_preview
from nvgram.services.client_service import ClientService


class PinnedMessagesDialog(wx.Dialog):
    """View, jump to, or unpin pinned messages in a chat."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_jump: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(parent, title="Pinned Messages", size=(480, 360))
        self._chat_id = chat_id
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._on_jump = on_jump
        self._messages: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Pinned Messages")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        jump_btn = wx.Button(self, label="&Jump to Message")
        unpin_btn = wx.Button(self, label="&Unpin")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        row.Add(jump_btn, 0, wx.RIGHT, 8)
        row.Add(unpin_btn, 0)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._jump_selected())
        jump_btn.Bind(wx.EVT_BUTTON, lambda _e: self._jump_selected())
        unpin_btn.Bind(wx.EVT_BUTTON, self._on_unpin)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._run_async(self._load())

    async def _load(self) -> None:
        try:
            msgs = await self._chat_svc.get_pinned_messages(self._chat_id)
            wx.CallAfter(self._apply, msgs)
        except Exception:
            pass

    def _apply(self, msgs: list[dict[str, Any]]) -> None:
        self._messages = msgs
        self._list.Clear()
        for m in msgs:
            self._list.Append(format_message_preview(m, max_len=90) or "Message")
        if msgs:
            self._list.SetSelection(0)

    def _jump_selected(self) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages) and self._on_jump is not None:
            mid = int(self._messages[idx]["id"])
            self.EndModal(wx.ID_OK)
            self._on_jump(mid)

    def _on_unpin(self, _event: wx.CommandEvent) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages):
            mid = int(self._messages[idx]["id"])
            self._run_async(self._unpin_and_reload(mid))

    async def _unpin_and_reload(self, mid: int) -> None:
        await self._chat_svc.unpin_message(self._chat_id, mid)
        await self._load()


class GroupManageDialog(wx.Dialog):
    """Edit group/channel title, description, invite link, or leave/clear history."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        client: ClientService,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_left_chat: Callable[[], None] | None = None,
    ) -> None:
        chat = client.chats.get(chat_id, {})
        super().__init__(parent, title=f"Manage — {chat.get('title', 'Chat')}", size=(460, 340))
        self._chat_id = chat_id
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._on_left_chat = on_left_chat

        root = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(2, 2, 8, 8)
        grid.AddGrowableCol(1, 1)
        grid.Add(wx.StaticText(self, label="&Title:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._title = wx.TextCtrl(self, value=str(chat.get("title", "")))
        grid.Add(self._title, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label="&Description:"), 0, wx.ALIGN_TOP)
        self._desc = wx.TextCtrl(self, style=wx.TE_MULTILINE, size=(-1, 80))
        grid.Add(self._desc, 1, wx.EXPAND)
        root.Add(grid, 1, wx.ALL | wx.EXPAND, 12)

        row = wx.BoxSizer(wx.HORIZONTAL)
        save_btn = wx.Button(self, label="&Save Info")
        leave_btn = wx.Button(self, label="&Leave Chat")
        clear_btn = wx.Button(self, label="C&lear History")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        row.Add(save_btn, 0, wx.RIGHT, 6)
        row.Add(leave_btn, 0, wx.RIGHT, 6)
        row.Add(clear_btn, 0)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        save_btn.Bind(wx.EVT_BUTTON, self._on_save)
        leave_btn.Bind(wx.EVT_BUTTON, self._on_leave)
        clear_btn.Bind(wx.EVT_BUTTON, self._on_clear)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

    def _on_save(self, _event: wx.CommandEvent) -> None:
        t = self._title.GetValue().strip()
        d = self._desc.GetValue().strip()
        if t:
            self._run_async(self._chat_svc.set_chat_title(self._chat_id, t))
        if d:
            self._run_async(self._chat_svc.set_chat_description(self._chat_id, d))
        self.Close()

    def _on_leave(self, _event: wx.CommandEvent) -> None:
        if wx.MessageBox("Leave this group/channel?", "Leave", wx.YES_NO, self) == wx.YES:
            self._run_async(self._chat_svc.leave_chat(self._chat_id))
            self.Close()
            if self._on_left_chat is not None:
                self._on_left_chat()

    def _on_clear(self, _event: wx.CommandEvent) -> None:
        if wx.MessageBox("Clear chat history?", "Clear History", wx.YES_NO, self) == wx.YES:
            self._run_async(self._chat_svc.delete_chat_history(self._chat_id, remove_from_chat_list=False))
            self.Close()
