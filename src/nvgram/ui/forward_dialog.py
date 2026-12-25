"""Accessible multi-select Forward dialog showing chats and contacts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import wx

from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService


@dataclass(slots=True, frozen=True)
class ForwardTarget:
    """A chat or contact destination for forwarding messages."""

    kind: str  # "chat" | "user"
    label: str
    chat_id: int = 0
    user_id: int = 0

    @property
    def key(self) -> tuple[str, int]:
        return (self.kind, self.chat_id if self.kind == "chat" else self.user_id)


class ForwardDialog(wx.Dialog):
    """Multi-select dialog to forward messages to one or more chats and contacts."""

    def __init__(
        self,
        parent: wx.Window,
        message_count: int,
        client: ClientService,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(
            parent,
            title=f"Forward {message_count} Message(s)",
            size=(460, 480),
        )
        self._client = client
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._all_targets: list[ForwardTarget] = []
        self._visible_targets: list[ForwardTarget] = []
        self._checked_keys: set[tuple[str, int]] = set()
        self._private_user_ids: set[int] = set()

        for chat in self._client.get_sorted_chats("chatListMain"):
            cid = int(chat.get("id", 0))
            if not cid:
                continue
            title = str(chat.get("title") or f"Chat {cid}")
            ctype = chat.get("type", {})
            if ctype.get("@type") == "chatTypePrivate":
                uid = int(ctype.get("user_id", 0))
                if uid:
                    self._private_user_ids.add(uid)
            self._all_targets.append(ForwardTarget(kind="chat", label=title, chat_id=cid))

        root = wx.BoxSizer(wx.VERTICAL)
        filter_row = wx.BoxSizer(wx.HORIZONTAL)
        filter_row.Add(
            wx.StaticText(self, label="&Filter:"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
            6,
        )
        self._filter_ctrl = wx.TextCtrl(self)
        self._filter_ctrl.SetName("Filter chats and contacts")
        self._filter_ctrl.SetHint("Search chats or contacts...")
        filter_row.Add(self._filter_ctrl, 1, wx.EXPAND)
        root.Add(filter_row, 0, wx.ALL | wx.EXPAND, 10)

        self._list = wx.CheckListBox(self)
        self._list.SetName("Chats and Contacts")
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)

        self._status_label = wx.StaticText(self, label="Select one or more recipients.")
        root.Add(self._status_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)

        opts_row = wx.BoxSizer(wx.HORIZONTAL)
        self._send_copy_cb = wx.CheckBox(self, label="&Hide sender name (send as copy)")
        self._remove_caption_cb = wx.CheckBox(self, label="&Remove caption")
        opts_row.Add(self._send_copy_cb, 0, wx.RIGHT, 12)
        opts_row.Add(self._remove_caption_cb, 0)
        root.Add(opts_row, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self._send_btn = wx.Button(self, wx.ID_OK, "&Send")
        self._send_btn.SetDefault()
        cancel_btn = wx.Button(self, wx.ID_CANCEL, "&Cancel")
        btn_row.AddStretchSpacer()
        btn_row.Add(self._send_btn, 0, wx.RIGHT, 8)
        btn_row.Add(cancel_btn, 0)
        root.Add(btn_row, 0, wx.ALL | wx.EXPAND, 10)
        self.SetSizer(root)

        self._filter_ctrl.Bind(wx.EVT_TEXT, lambda _e: self._rebuild_list())
        self._list.Bind(wx.EVT_CHECKLISTBOX, self._on_check_changed)
        self._send_btn.Bind(wx.EVT_BUTTON, self._on_send)

        self._rebuild_list()
        self._list.SetFocus()
        self._run_async(self._load_contacts())

    async def _load_contacts(self) -> None:
        try:
            contacts = await self._chat_svc.get_contacts()
            extra: list[ForwardTarget] = []
            for user in contacts:
                uid = int(user.get("id", 0))
                if not uid or uid in self._private_user_ids:
                    continue
                name = " ".join(
                    p for p in (user.get("first_name", ""), user.get("last_name", "")) if p
                ).strip()
                if not name:
                    name = f"User {uid}"
                extra.append(ForwardTarget(kind="user", label=f"{name} (Contact)", user_id=uid))
            if extra:
                extra.sort(key=lambda t: t.label.lower())
                wx.CallAfter(self._append_contacts, extra)
        except Exception:
            pass

    def _append_contacts(self, extra: list[ForwardTarget]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._all_targets.extend(extra)
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        query = self._filter_ctrl.GetValue().strip().lower()
        self._visible_targets = [
            t for t in self._all_targets if not query or query in t.label.lower()
        ]
        self._list.Clear()
        for idx, target in enumerate(self._visible_targets):
            self._list.Append(target.label)
            if target.key in self._checked_keys:
                self._list.Check(idx, True)
        if self._visible_targets:
            self._list.SetSelection(0)
        self._update_status()

    def _on_check_changed(self, event: wx.CommandEvent) -> None:
        idx = event.GetInt()
        if 0 <= idx < len(self._visible_targets):
            key = self._visible_targets[idx].key
            if self._list.IsChecked(idx):
                self._checked_keys.add(key)
            else:
                self._checked_keys.discard(key)
        self._update_status()

    def _update_status(self) -> None:
        n = len(self._checked_keys)
        self._status_label.SetLabel(
            f"{n} recipient(s) selected." if n else "Select one or more recipients."
        )

    def _on_send(self, _event: wx.CommandEvent) -> None:
        if not self._checked_keys:
            idx = self._list.GetSelection()
            if 0 <= idx < len(self._visible_targets):
                self._checked_keys.add(self._visible_targets[idx].key)
        if self._checked_keys:
            self.EndModal(wx.ID_OK)

    def get_selected_targets(self) -> list[ForwardTarget]:
        return [t for t in self._all_targets if t.key in self._checked_keys]

    def get_options(self) -> tuple[bool, bool]:
        """Return (send_copy, remove_caption)."""
        return self._send_copy_cb.GetValue(), self._remove_caption_cb.GetValue()
