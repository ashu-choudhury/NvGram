"""Accessible Sticker Picker dialog searchable by emoji or keyword."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.message_service import MessageService


class StickerDialog(wx.Dialog):
    """Search stickers by emoji/keyword and send via Enter."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
    ) -> None:
        super().__init__(parent, title="Send Sticker", size=(420, 360))
        self._chat_id = chat_id
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._reply_to_id = reply_to_message_id
        self._message_thread_id = message_thread_id
        self._stickers: list[dict[str, Any]] = []
        self._search_gen = 0
        self._search_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_search_timer, self._search_timer)

        root = wx.BoxSizer(wx.VERTICAL)
        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(self, label="&Search:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._query = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self._query.SetName("Search stickers")
        self._query.SetHint("Type emoji or keyword (e.g. 👍, happy)...")
        srow.Add(self._query, 1, wx.EXPAND)
        root.Add(srow, 0, wx.ALL | wx.EXPAND, 8)

        self._list = wx.ListBox(self)
        self._list.SetName("Stickers")
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)

        brow = wx.BoxSizer(wx.HORIZONTAL)
        send_btn = wx.Button(self, label="Send Sticker")
        send_btn.SetDefault()
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)
        brow.Add(send_btn, 0, wx.RIGHT, 8)
        brow.AddStretchSpacer()
        brow.Add(close_btn, 0)
        root.Add(brow, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)

        self._query.Bind(wx.EVT_TEXT, self._on_search_text)
        self._query.Bind(wx.EVT_TEXT_ENTER, self._on_search)
        self._query.Bind(wx.EVT_KEY_DOWN, self._on_query_key)
        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._send_selected())
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
        send_btn.Bind(wx.EVT_BUTTON, lambda _e: self._send_selected())
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self.Bind(wx.EVT_CLOSE, self._on_close)

        self._run_async(self._search("👍", self._search_gen))
        self._query.SetFocus()

    def _on_close(self, event: wx.CloseEvent) -> None:
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        event.Skip()

    def Destroy(self) -> bool:  # noqa: N802
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        return super().Destroy()

    def _on_search_text(self, _event: wx.CommandEvent) -> None:
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        self._search_timer.StartOnce(250)

    def _on_search_timer(self, _event: wx.TimerEvent) -> None:
        self._on_search(None)

    def _on_query_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_DOWN and self._stickers:
            self._list.SetFocus()
            self._list.SetSelection(0)
            return
        event.Skip()

    def _on_list_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._send_selected()
            return
        event.Skip()

    def _on_search(self, _event: wx.Event | None) -> None:
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        q = self._query.GetValue().strip() or "👍"
        self._search_gen += 1
        self._run_async(self._search(q, self._search_gen))

    async def _search(self, query: str, gen: int) -> None:
        try:
            stickers = await self._msg_svc.search_stickers(query)
            if gen != self._search_gen:
                return
            wx.CallAfter(self._apply, stickers, gen)
        except Exception:
            pass

    def _apply(self, stickers: list[dict[str, Any]], gen: int | None = None) -> None:
        if not self or self.IsBeingDeleted():
            return
        if gen is not None and gen != self._search_gen:
            return
        self._stickers = stickers
        self._list.Clear()
        for idx, s in enumerate(stickers):
            emoji = s.get("emoji", "")
            self._list.Append(f"Sticker {idx + 1} {emoji}".strip())
        if stickers:
            self._list.SetSelection(0)

    def _send_selected(self) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._stickers):
            fid = int(self._stickers[idx].get("sticker", {}).get("id", 0))
            if fid:
                self._run_async(
                    self._msg_svc.send_sticker(
                        self._chat_id,
                        fid,
                        reply_to_message_id=self._reply_to_id,
                        message_thread_id=self._message_thread_id,
                    )
                )
                self.EndModal(wx.ID_OK)
