"""Accessible Group Voice Chat dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx
from nvgram.ui.integrated import choose_caller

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
        on_audio: Callable[..., None] | None = None,
    ) -> None:
        title = client.chats.get(chat_id, {}).get("title", f"Chat {chat_id}")
        super().__init__(None, title=f"Voice Chat — {title}", size=(600, 450))
        self._chat_id = chat_id
        self._gc_id = group_call_id
        self._bus = bus
        self._calls = calls
        self._client = client
        self._run_async = run_async
        self._on_closed = on_closed
        self._ending = False
        self._closing = False

        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)
        self._status = wx.StaticText(panel, label="Connected to Group Voice Chat")
        root.Add(self._status, 0, wx.ALL | wx.EXPAND, 10)

        self._participant_keys: list[int] = []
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
        options = wx.BoxSizer(wx.HORIZONTAL)
        self._volume = wx.Button(panel, label="Participant &volume…")
        self._more = wx.Button(panel, label="Load &more participants")
        self._volume.Bind(wx.EVT_BUTTON, self._on_volume)
        self._more.Bind(wx.EVT_BUTTON, lambda e: self._request(
            self._more, self._calls.load_participants(self._gc_id), "Participant list refreshed."))
        self._invite = wx.Button(panel, label="&Invite…")
        self._invite.Bind(wx.EVT_BUTTON, self._on_invite)
        options.Add(self._invite, 0, wx.RIGHT, 8)
        options.Add(self._volume, 0, wx.RIGHT, 8)
        options.Add(self._more)
        root.Add(options, 0, wx.ALL, 8)
        if on_audio:
            audio = wx.Button(panel, label="Noise &filters and diagnostics…")
            audio.Bind(wx.EVT_BUTTON, on_audio)
            root.Add(audio, 0, wx.ALL, 8)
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
        if self._closing:
            event.Skip()
            return
        self._closing = True
        self._unsub()
        if self._gc_id in self._calls.group_calls:
            action = self._calls.end_group_call if self._ending else self._calls.leave_group_call
            self._run_async(action(self._gc_id))
        cb = self._on_closed
        self._on_closed = None
        if cb is not None:
            cb(self._gc_id)
        event.Skip()

    def _on_participants_updated(self, event: GroupCallParticipantsUpdated) -> None:
        if not self._closing and event.group_call_id == self._gc_id:
            self._refresh_participants()

    def _refresh_participants(self) -> None:
        sess = self._calls.group_calls.get(self._gc_id)
        if sess is None:
            return
        self._mute_btn.SetLabel("&Unmute" if sess.is_muted else "M&ute")
        self._hand_btn.SetLabel("Lower &hand" if sess.hand_raised else "Raise &hand")
        index = self._list.GetSelection()
        selected = self._participant_keys[index] if 0 <= index < len(self._participant_keys) else None
        participants = sess.participants.copy()
        labels = []
        for p in participants.values():
            pid = p.get("participant_id", {})
            name = "Participant"
            if pid.get("@type") == "messageSenderUser":
                uid = int(pid.get("user_id", 0))
                name = self._client.users.get(uid, {}).get("first_name", f"User {uid}")
            flags: list[str] = []
            if pid.get("@type") == "messageSenderChat":
                name = self._client.chats.get(pid.get("chat_id"), {}).get("title", "Channel")
            if p.get("is_current_user"):
                flags.append("You")
            if p.get("volume_level", 10000) != 10000:
                flags.append(f"Volume {p['volume_level'] / 100:g}%")
            if p.get("is_speaking"):
                flags.append("Speaking")
            elif p.get("is_muted_for_all_users") or p.get("is_muted_for_current_user"):
                flags.append("Muted")
            if p.get("is_hand_raised"):
                flags.append("Hand Raised")
            label = f"{name} — {', '.join(flags)}" if flags else name
            labels.append(label)
        keys = list(participants)
        if keys != self._participant_keys:
            self._participant_keys = keys
            self._list.Set(labels)
            if selected in participants:
                self._list.SetSelection(keys.index(selected))
            elif labels and index >= 0:
                self._list.SetSelection(min(index, len(labels) - 1))
        else:
            for row, label in enumerate(labels):
                if self._list.GetString(row) != label:
                    self._list.SetString(row, label)

    def _on_toggle_mute(self, _e: wx.CommandEvent) -> None:
        sess = self._calls.group_calls.get(self._gc_id)
        if sess is None:
            return
        self._mute_btn.Disable()
        future = self._run_async(self._calls.toggle_group_call_mute(self._gc_id, not sess.is_muted))
        future.add_done_callback(lambda f: wx.CallAfter(self._mute_finished, f))

    def _mute_finished(self, future):
        if not self or self._closing:
            return
        self._mute_btn.Enable()
        self._refresh_participants()
        try:
            future.result()
        except Exception:
            self._status.SetLabel("Could not change group mute. Check your permissions.")
        else:
            self._status.SetLabel("Connected to Group Voice Chat")

    def _on_raise_hand(self, _e: wx.CommandEvent) -> None:
        session = self._calls.group_calls.get(self._gc_id)
        if session:
            raised = not session.hand_raised
            self._request(self._hand_btn, self._calls.raise_hand(self._gc_id,raised),
                          "Hand raised." if raised else "Hand lowered.")

    def _on_volume(self,event):
        index = self._list.GetSelection()
        session = self._calls.group_calls.get(self._gc_id)
        if not session or index < 0:
            self._report("Choose a participant first.")
            return
        key = self._participant_keys[index]
        p = session.participants.get(key)
        if not p or p.get("is_current_user"):
            self._report("Choose another participant.")
            return
        level = wx.GetNumberFromUser(self._list.GetString(index),"Volume percent","Participant volume",
            max(1,p.get("volume_level",10000)//100),1,200,self)
        if level > 0:
            self._request(self._volume,self._calls.set_participant_volume(self._gc_id,key,level),
                          f"Volume set to {level} percent.")

    def _report(self,text):
        self._status.SetLabel(text)
        self._bus.publish_soon(SpeechAnnounceRequested(text, True))

    def _on_invite(self, event):
        session = self._calls.group_calls.get(self._gc_id)
        if not session:
            return
        excluded = {p["participant_id"].get("user_id") for p in session.participants.copy().values()}
        uid = choose_caller(self, self._client, excluded, "Invite to voice chat", "Invite")
        if uid and self and not self._closing:
            self._request(self._invite, self._calls.invite_voice_chat(self._gc_id, uid),
                          "Invitation requested.")

    def _request(self,button,coro,success):
        button.Disable()
        future = self._run_async(coro)
        future.add_done_callback(lambda f: wx.CallAfter(self._finished,button,success,f))

    def _finished(self,button,success,future):
        if not self or self._closing:
            return
        button.Enable()
        try:
            future.result()
        except Exception as exc:
            self._report(f"Request failed. {exc}")
            return
        self._refresh_participants()
        self._report(success)

    def _on_leave(self, _e: wx.CommandEvent) -> None:
        self.Close()

    def _on_end(self, _e: wx.CommandEvent) -> None:
        if wx.MessageBox("End the voice chat for everyone?", "End voice chat",
                         wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self) != wx.YES:
            return
        self._ending = True
        self.Close()
