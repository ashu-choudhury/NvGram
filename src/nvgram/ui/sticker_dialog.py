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
    ) -> None:
        super().__init__(parent, title="Send Sticker", size=(420, 360))
        self._chat_id = chat_id
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._reply_to_id = reply_to_message_id
        self._stickers: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(self, label="&Search:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._query = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self._query.SetHint("Type emoji or keyword (e.g. 👍, happy)...")
        go_btn = wx.Button(self, label="&Go")
        srow.Add(self._query, 1, wx.RIGHT, 6)
        srow.Add(go_btn, 0)
        root.Add(srow, 0, wx.ALL | wx.EXPAND, 8)

        self._list = wx.ListBox(self)
        self._list.SetName("Stickers")
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)

        brow = wx.BoxSizer(wx.HORIZONTAL)
        send_btn = wx.Button(self, label="&Send Sticker")
        send_btn.SetDefault()
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        brow.Add(send_btn, 0, wx.RIGHT, 8)
        brow.AddStretchSpacer()
        brow.Add(close_btn, 0)
        root.Add(brow, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)

        self._query.Bind(wx.EVT_TEXT_ENTER, self._on_search)
        go_btn.Bind(wx.EVT_BUTTON, self._on_search)
        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._send_selected())
        send_btn.Bind(wx.EVT_BUTTON, lambda _e: self._send_selected())
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._run_async(self._search("👍"))
        self._query.SetFocus()

    def _on_search(self, _event: wx.Event) -> None:
        q = self._query.GetValue().strip() or "👍"
        self._run_async(self._search(q))

    async def _search(self, query: str) -> None:
        try:
            stickers = await self._msg_svc.search_stickers(query)
            wx.CallAfter(self._apply, stickers)
        except Exception:
            pass

    def _apply(self, stickers: list[dict[str, Any]]) -> None:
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
                        self._chat_id, fid, reply_to_message_id=self._reply_to_id
                    )
                )
                self.EndModal(wx.ID_OK)
