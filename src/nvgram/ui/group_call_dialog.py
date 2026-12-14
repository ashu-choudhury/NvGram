"""Accessible Group Voice Chat dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import GroupCallParticipantsUpdated, SpeechAnnounceRequested
from nvgram.media.call_service import CallService
from nvgram.services.client_service import ClientService


class GroupCallDialog(wx.Frame):
    """Dedicated OS window for Group Voice Chats with participants, Mute, Raise Hand, Leave/End."""

    def __init__(
        self,
        parent: wx.Window | None,
        chat_id: int,
        group_call_id: int,
        bus: EventBus,
        calls: CallService,
        client: ClientService,
        run_async: Callable[[Any], None],
        on_closed: Callable[[int], Any] | None = None,
    ) -> None:
        title = client.chats.get(chat_id, {}).get("title", f"Chat {chat_id}")
        super().__init__(None, title=f"Voice Chat — {title}", size=(500, 390))
        self._chat_id = chat_id
        self._gc_id = group_call_id
        self._bus = bus
        self._calls = calls
        self._client = client
        self._run_async = run_async
        self._on_closed = on_closed

        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)
        self._status = wx.StaticText(panel, label="Connected to Group Voice Chat")
        root.Add(self._status, 0, wx.ALL | wx.EXPAND, 10)

        self._list = wx.ListBox(panel)
        self._list.SetName("Voice Chat Participants")
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self._mute_btn = wx.Button(panel, label="&Unmute")
        self._hand_btn = wx.Button(panel, label="Raise &Hand")
        self._leave_btn = wx.Button(panel, label="&Leave")
        self._end_btn = wx.Button(panel, label="&End Chat")
        for b in (self._mute_btn, self._hand_btn, self._leave_btn, self._end_btn):
            row.Add(b, 1, wx.RIGHT, 6)
        root.Add(row, 0, wx.ALL | wx.EXPAND, 10)
        panel.SetSizer(root)
        self.Centre()

        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_toggle_mute)
        self._hand_btn.Bind(wx.EVT_BUTTON, self._on_raise_hand)
        self._leave_btn.Bind(wx.EVT_BUTTON, self._on_leave)
        self._end_btn.Bind(wx.EVT_BUTTON, self._on_end)
        self._unsub = self._bus.subscribe_ui(
            GroupCallParticipantsUpdated, self._on_participants_updated
        )
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._refresh_participants()

    def _on_close(self, event: wx.CloseEvent) -> None:
        self._unsub()
        cb = self._on_closed
        self._on_closed = None
        if cb is not None:
            cb(self._gc_id)
        event.Skip()

    def _on_participants_updated(self, event: GroupCallParticipantsUpdated) -> None:
        if event.group_call_id == self._gc_id:
            self._refresh_participants()

    def _refresh_participants(self) -> None:
        sess = self._calls.group_calls.get(self._gc_id)
        self._list.Clear()
        if sess is None:
            return
        self._mute_btn.SetLabel("&Unmute" if sess.is_muted else "M&ute")
        for p in sess.participants.values():
            pid = p.get("participant_id", {})
            name = "Participant"
            if pid.get("@type") == "messageSenderUser":
                uid = int(pid.get("user_id", 0))
                name = self._client.users.get(uid, {}).get("first_name", f"User {uid}")
            flags: list[str] = []
            if p.get("is_speaking"):
                flags.append("Speaking")
            elif p.get("is_muted_for_all_users") or p.get("is_muted_for_current_user"):
                flags.append("Muted")
            if p.get("is_hand_raised"):
                flags.append("Hand Raised")
            label = f"{name} — {', '.join(flags)}" if flags else name
            self._list.Append(label)

    def _on_toggle_mute(self, _e: wx.CommandEvent) -> None:
        sess = self._calls.group_calls.get(self._gc_id)
        if sess is None:
            return
        new_muted = not sess.is_muted
        self._run_async(self._calls.toggle_group_call_mute(self._gc_id, new_muted))
        self._mute_btn.SetLabel("&Unmute" if new_muted else "M&ute")
        self._run_async(
            self._bus.publish(
                SpeechAnnounceRequested("Muted" if new_muted else "Unmuted", True)
            )
        )

    def _on_raise_hand(self, _e: wx.CommandEvent) -> None:
        self._run_async(self._calls.raise_hand(self._gc_id))
        self._run_async(self._bus.publish(SpeechAnnounceRequested("Hand raised", True)))

    def _on_leave(self, _e: wx.CommandEvent) -> None:
        self._run_async(self._calls.leave_group_call(self._gc_id))
        self.Close()

    def _on_end(self, _e: wx.CommandEvent) -> None:
        self._run_async(self._calls.end_group_call(self._gc_id))
        self.Close()
