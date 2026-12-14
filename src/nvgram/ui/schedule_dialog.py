"""Accessible Schedule Send & Scheduled Messages Queue dialogs."""

from __future__ import annotations

import datetime
import time
from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.message_service import MessageService
from nvgram.ui.message_formatting import format_message_preview


class ScheduleSendDialog(wx.Dialog):
    """Choose a schedule time or silent send for the current message."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, title="Schedule / Send Options", size=(400, 260))
        self.schedule_timestamp: int = 0
        self.silent: bool = False

        root = wx.BoxSizer(wx.VERTICAL)
        self._presets = wx.RadioBox(
            self,
            label="Send Time",
            choices=[
                "Send Now (Silent / Without Sound)",
                "In 1 Hour",
                "In 3 Hours",
                "Tomorrow at 9:00 AM",
                "Custom (Minutes from now)",
            ],
            majorDimension=1,
            style=wx.RA_SPECIFY_COLS,
        )
        root.Add(self._presets, 0, wx.ALL | wx.EXPAND, 10)

        crow = wx.BoxSizer(wx.HORIZONTAL)
        crow.Add(wx.StaticText(self, label="Custom &minutes:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._mins_spin = wx.SpinCtrl(self, min=1, max=525600, initial=30)
        crow.Add(self._mins_spin, 0)
        root.Add(crow, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        btns = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns:
            root.Add(btns, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)

    def _on_ok(self, _event: wx.CommandEvent) -> None:
        sel = self._presets.GetSelection()
        now = int(time.time())
        if sel == 0:
            self.silent = True
            self.schedule_timestamp = 0
        elif sel == 1:
            self.schedule_timestamp = now + 3600
        elif sel == 2:
            self.schedule_timestamp = now + 10800
        elif sel == 3:
            tomorrow = datetime.datetime.now() + datetime.timedelta(days=1)
            target = tomorrow.replace(hour=9, minute=0, second=0, microsecond=0)
            self.schedule_timestamp = int(target.timestamp())
        else:
            self.schedule_timestamp = now + self._mins_spin.GetValue() * 60
        self.EndModal(wx.ID_OK)


class ScheduledQueueDialog(wx.Dialog):
    """View, send now, or delete scheduled messages in a chat."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(parent, title="Scheduled Messages", size=(480, 360))
        self._chat_id = chat_id
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._messages: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Scheduled Messages")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        send_now_btn = wx.Button(self, label="Send &Now")
        del_btn = wx.Button(self, label="&Delete")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        row.Add(send_now_btn, 0, wx.RIGHT, 8)
        row.Add(del_btn, 0)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        send_now_btn.Bind(wx.EVT_BUTTON, self._on_send_now)
        del_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())

        self._run_async(self._load())

    async def _load(self) -> None:
        try:
            msgs = await self._msg_svc.get_scheduled_messages(self._chat_id)
            wx.CallAfter(self._apply, msgs)
        except Exception:
            pass

    def _apply(self, msgs: list[dict[str, Any]]) -> None:
        self._messages = msgs
        self._list.Clear()
        for m in msgs:
            txt = format_message_preview(m, max_len=80) or "Message"
            ts = int(m.get("scheduling_state", {}).get("send_date", 0))
            when = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "Soon"
            self._list.Append(f"{when}: {txt}")

    def _on_send_now(self, _event: wx.CommandEvent) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages):
            mid = int(self._messages[idx]["id"])
            self._run_async(self._send_and_reload(mid))

    async def _send_and_reload(self, mid: int) -> None:
        await self._msg_svc.send_scheduled_now(self._chat_id, mid)
        await self._load()

    def _on_delete(self, _event: wx.CommandEvent) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages):
            mid = int(self._messages[idx]["id"])
            self._run_async(self._del_and_reload(mid))

    async def _del_and_reload(self, mid: int) -> None:
        await self._msg_svc.delete_messages(self._chat_id, [mid], revoke=True)
        await self._load()
