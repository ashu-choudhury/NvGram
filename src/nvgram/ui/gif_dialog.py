"""Accessible Saved GIFs / Animations Picker dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.message_service import MessageService


class GifDialog(wx.Dialog):
    """Browse and send saved GIFs / animations."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
        reply_to_id: int = 0,
        message_thread_id: int = 0,
    ) -> None:
        super().__init__(parent, title="Saved GIFs", size=(420, 400))
        self._chat_id = chat_id
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._reply_to_id = reply_to_id
        self._message_thread_id = message_thread_id
        self._animations: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Saved GIFs")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        send_btn = wx.Button(self, wx.ID_OK, "&Send")
        send_btn.SetDefault()
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)
        btn_row.AddStretchSpacer()
        btn_row.Add(send_btn, 0, wx.RIGHT, 8)
        btn_row.Add(close_btn, 0)
        root.Add(btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        send_btn.Bind(wx.EVT_BUTTON, lambda _e: self._send_selected())
        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._send_selected())
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._list.SetFocus()
        self._run_async(self._load())

    async def _load(self) -> None:
        try:
            anims = await self._msg_svc.get_saved_animations()
            wx.CallAfter(self._populate, anims)
        except Exception:
            pass

    def _populate(self, anims: list[dict[str, Any]]) -> None:
        if not self:
            return
        self._animations = anims
        self._list.Clear()
        for idx, anim in enumerate(anims, start=1):
            fname = str(anim.get("file_name") or f"GIF #{idx}")
            dur = int(anim.get("duration", 0) or 0)
            w = int(anim.get("width", 0) or 0)
            h = int(anim.get("height", 0) or 0)
            label = f"{fname} ({w}x{h}, {dur}s)" if w and h else fname
            self._list.Append(label)
        if anims:
            self._list.SetSelection(0)

    def _send_selected(self) -> None:
        idx = self._list.GetSelection()
        if not (0 <= idx < len(self._animations)):
            return
        anim = self._animations[idx]
        fid = int(anim.get("animation", {}).get("id", 0))
        if fid > 0:
            self._run_async(
                self._msg_svc.send_animation(
                    self._chat_id,
                    file_id=fid,
                    reply_to_message_id=self._reply_to_id,
                    message_thread_id=self._message_thread_id,
                )
            )
            self.Close()
