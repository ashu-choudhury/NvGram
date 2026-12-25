"""Accessible Forum Topics dialog for Telegram Forum Supergroups."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.chat_service import ChatService


class TopicsDialog(wx.Dialog):
    """Lists Forum Topics with Enter to open, Create, Pin, Close, and Delete."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        title: str,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_open_topic: Callable[[int, int], None],
    ) -> None:
        super().__init__(parent, title=f"Forum Topics — {title}", size=(500, 420))
        self._chat_id = chat_id
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._on_open_topic = on_open_topic
        self._topics: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Forum Topics")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        open_btn = wx.Button(self, label="Open Topic")
        open_btn.SetDefault()
        new_btn = wx.Button(self, label="New Topic...")
        pin_btn = wx.Button(self, label="Pin / Unpin")
        close_topic_btn = wx.Button(self, label="Close / Reopen")
        del_btn = wx.Button(self, label="Delete")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)

        for b in (open_btn, new_btn, pin_btn, close_topic_btn, del_btn):
            row.Add(b, 0, wx.RIGHT, 6)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._open_selected())
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
        open_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_selected())
        new_btn.Bind(wx.EVT_BUTTON, self._on_new)
        pin_btn.Bind(wx.EVT_BUTTON, self._on_toggle_pinned)
        close_topic_btn.Bind(wx.EVT_BUTTON, self._on_toggle_closed)
        del_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._run_async(self._load())
        self._list.SetFocus()

    async def _load(self) -> None:
        try:
            topics = await self._chat_svc.get_forum_topics(self._chat_id)
            wx.CallAfter(self._apply, topics)
        except Exception:
            pass

    def _on_list_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._open_selected()
            return
        event.Skip()

    def _apply(self, topics: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._topics = topics
        self._list.Clear()
        for t in topics:
            info = t.get("info", {})
            name = info.get("name", "Topic")
            unread = int(t.get("unread_count", 0))
            parts = [name]
            if t.get("is_pinned"):
                parts.append("Pinned")
            if info.get("is_closed"):
                parts.append("Closed")
            if unread > 0:
                parts.append(f"{unread} unread")
            self._list.Append(" — ".join(parts))
        if topics:
            self._list.SetSelection(0)

    def _selected_topic(self) -> dict[str, Any] | None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._topics):
            return self._topics[idx]
        return None

    def _open_selected(self) -> None:
        t = self._selected_topic()
        if t is None:
            return
        thread_id = int(t.get("info", {}).get("message_thread_id", 0))
        self.EndModal(wx.ID_OK)
        self._on_open_topic(self._chat_id, thread_id)

    def _on_new(self, _event: wx.CommandEvent) -> None:
        name = wx.GetTextFromUser("New topic name:", "Create Forum Topic", "", self)
        if name.strip():
            self._run_async(self._create_and_reload(name.strip()))

    async def _create_and_reload(self, name: str) -> None:
        await self._chat_svc.create_forum_topic(self._chat_id, name)
        await self._load()

    def _on_toggle_closed(self, _event: wx.CommandEvent) -> None:
        t = self._selected_topic()
        if t is None:
            return
        info = t.get("info", {})
        tid = int(info.get("message_thread_id", 0))
        closed = bool(info.get("is_closed", False))
        if tid:
            self._run_async(self._toggle_and_reload(tid, not closed))

    async def _toggle_and_reload(self, tid: int, closed: bool) -> None:
        await self._chat_svc.close_forum_topic(self._chat_id, tid, closed)
        await self._load()

    def _on_toggle_pinned(self, _event: wx.CommandEvent) -> None:
        t = self._selected_topic()
        if t is None:
            return
        tid = int((t.get("info") or {}).get("message_thread_id", 0))
        pinned = bool(t.get("is_pinned", False))
        if tid:
            self._run_async(self._toggle_pin_and_reload(tid, not pinned))

    async def _toggle_pin_and_reload(self, tid: int, pinned: bool) -> None:
        try:
            await self._chat_svc.toggle_forum_topic_pinned(self._chat_id, tid, pinned)
            await self._load()
        except Exception:
            pass

    def _on_delete(self, _event: wx.CommandEvent) -> None:
        t = self._selected_topic()
        if t is None:
            return
        info = t.get("info") or {}
        tid = int(info.get("message_thread_id", 0))
        name = str(info.get("name", "this topic"))
        if tid and wx.MessageBox(f"Delete topic '{name}'?", "Delete Topic", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) == wx.YES:
            self._run_async(self._del_and_reload(tid))

    async def _del_and_reload(self, tid: int) -> None:
        await self._chat_svc.delete_forum_topic(self._chat_id, tid)
        await self._load()
