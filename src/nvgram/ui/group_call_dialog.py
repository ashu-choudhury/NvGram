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
from nvgram.ui.call_dialog import AddPeopleToCallDialog, _CallAudioSettingsDialog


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
        title = client.chats.get(chat_id, {}).get("title") or self._smart_title(calls, client, group_call_id)
        super().__init__(None, title=f"Voice Chat — {title}", size=(560, 400))
        self._chat_id = chat_id
        self._gc_id = group_call_id
        self._bus = bus
        self._calls = calls
        self._client = client
        self._run_async = run_async
        self._on_closed = on_closed
        self._ending = False
        self._closing = False
        self._raised_hands: set[Any] = set()
        self._initial_sync = True

        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)
        self._status = wx.StaticText(panel, label=f"Voice Chat — {title}")
        status_font = self._status.GetFont()
        status_font.MakeBold()
        status_font.SetPointSize(status_font.GetPointSize() + 1)
        self._status.SetFont(status_font)
        root.Add(self._status, 0, wx.ALL | wx.EXPAND, 12)

        self._enc_btn = wx.Button(panel, label="🔒 Encrypted inside Telegram")
        self._enc_btn.SetName("Encryption status")
        self._enc_btn.Bind(wx.EVT_BUTTON, self._on_encryption_clicked)
        root.Add(self._enc_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self._participant_keys: list[int] = []
        self._list = wx.ListBox(panel)
        self._list.SetName("Voice Chat Participants")
        self._list.Bind(wx.EVT_CONTEXT_MENU, self._on_participant_menu)
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self._mute_btn = wx.Button(panel, label="&Unmute")
        self._hand_btn = wx.Button(panel, label="Raise &Hand")
        self._audio_btn = wx.Button(panel, label="Audio &Settings…")
        self._invite = wx.Button(panel, label="&Add…")
        self._copy_link_btn = wx.Button(panel, label="Copy &Link")
        self._leave_btn = wx.Button(panel, label="&Leave")
        for b in (
            self._mute_btn,
            self._hand_btn,
            self._audio_btn,
            self._invite,
            self._copy_link_btn,
            self._leave_btn,
        ):
            row.Add(b, 1, wx.RIGHT, 6)
        root.Add(row, 0, wx.ALL | wx.EXPAND, 12)
        panel.SetSizer(root)
        self.Centre()

        self._audio_btn.Bind(wx.EVT_BUTTON, self._on_audio_settings)
        self._invite.Bind(wx.EVT_BUTTON, self._on_invite)
        self._copy_link_btn.Bind(wx.EVT_BUTTON, self._on_copy_link)
        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_toggle_mute)
        self._hand_btn.Bind(wx.EVT_BUTTON, self._on_raise_hand)
        self._leave_btn.Bind(wx.EVT_BUTTON, self._on_leave)
        self._unsub = self._bus.subscribe_ui(
            GroupCallParticipantsUpdated, self._on_participants_updated
        )
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._refresh_participants()

    @staticmethod
    def _smart_title(calls: CallService, client: ClientService, gc_id: int) -> str:
        sess = calls.group_calls.get(gc_id)
        if not sess or not sess.participants:
            return "Group Call"
        names: list[str] = []
        my_id = getattr(client, "my_user_id", 0)
        for p in sess.participants.values():
            pid = p.get("participant_id", {})
            if pid.get("@type") == "messageSenderUser":
                uid = int(pid.get("user_id", 0))
                if uid == my_id or p.get("is_current_user"):
                    continue
                name = client.users.get(uid, {}).get("first_name", f"User {uid}")
                names.append(name)
        if not names:
            return "Group Call"
        if len(names) <= 2:
            return f"Call with {', '.join(names)}"
        return f"Call with {names[0]} & {len(names) - 1} others"

    def _on_encryption_clicked(self, _event: wx.CommandEvent) -> None:
        wx.MessageBox(
            "🔒 Encrypted inside Telegram\n\n"
            "This group call is encrypted between your device and Telegram's servers "
            "(client-to-server encryption).\n"
            "Unlike 1-on-1 calls, group calls are not end-to-end encrypted, so everyone "
            "can join, speak, and manage participants seamlessly.",
            "Group Call Encryption",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )

    def _on_audio_settings(self, _event: wx.CommandEvent) -> None:
        with _CallAudioSettingsDialog(self, self._calls) as dlg:
            dlg.ShowModal()

    def _on_list_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            self._on_participant_menu(None)
            return
        event.Skip()

    def _on_participant_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        idx = self._list.GetSelection()
        if not (0 <= idx < len(self._participant_keys)):
            return
        key = self._participant_keys[idx]
        session = self._calls.group_calls.get(self._gc_id)
        if not session or key not in session.participants:
            return
        p = session.participants[key]
        is_muted = bool(p.get("is_muted_for_all_users") or p.get("is_muted_for_current_user"))
        menu = wx.Menu()
        m_mute = menu.Append(wx.ID_ANY, "&Unmute Participant" if is_muted else "&Mute Participant")
        m_vol = menu.Append(wx.ID_ANY, "Adjust &Volume…")
        menu.Bind(wx.EVT_MENU, lambda _e: self._toggle_participant_mute(p["participant_id"], not is_muted), m_mute)
        menu.Bind(wx.EVT_MENU, lambda _e: self._on_volume(None), m_vol)
        self._list.PopupMenu(menu)
        menu.Destroy()

    def _toggle_participant_mute(self, participant_id: dict[str, Any], muted: bool) -> None:
        async def _run() -> None:
            await self._calls._gateway.request(
                {
                    "@type": "toggleGroupCallParticipantIsMuted",
                    "group_call_id": self._gc_id,
                    "participant_id": participant_id,
                    "is_muted": muted,
                }
            )
        future = self._run_async(_run())
        if future is not None:
            future.add_done_callback(lambda f: wx.CallAfter(self._mute_participant_done, muted, f))

    def _mute_participant_done(self, muted: bool, future: Any) -> None:
        if not self or self._closing:
            return
        if future.exception():
            self._bus.publish_soon(
                SpeechAnnounceRequested(f"Telegram denied mute change: {future.exception()}", True)
            )
        else:
            self._bus.publish_soon(
                SpeechAnnounceRequested("Participant muted" if muted else "Participant unmuted", True)
            )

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
        self._hand_btn.SetLabel("&Unraise your hand" if sess.hand_raised else "Raise &Hand")
        index = self._list.GetSelection()
        selected = self._participant_keys[index] if 0 <= index < len(self._participant_keys) else None
        participants = sess.participants.copy()
        labels = []
        current_raised: set[Any] = set()
        for key, p in participants.items():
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
            else:
                flags.append("Unmuted")
            if p.get("is_hand_raised"):
                flags.append("Hand Raised")
                current_raised.add(key)
                if not self._initial_sync and key not in self._raised_hands and not p.get("is_current_user"):
                    self._bus.publish_soon(SpeechAnnounceRequested(f"{name} raised hand", False))
            label = f"{name} — {', '.join(flags)}" if flags else name
            labels.append(label)
        self._raised_hands = current_raised
        self._initial_sync = False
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
            self._request(self._list, self._calls.set_participant_volume(self._gc_id, key, level),
                          f"Volume set to {level} percent.")

    def _report(self,text):
        self._status.SetLabel(text)
        self._bus.publish_soon(SpeechAnnounceRequested(text, True))

    def _on_invite(self, event):
        session = self._calls.group_calls.get(self._gc_id)
        if not session:
            return
        excluded = {p["participant_id"].get("user_id") for p in session.participants.copy().values()}
        dlg = AddPeopleToCallDialog(self, self._client, excluded_ids=excluded)
        try:
            if dlg.ShowModal() == wx.ID_OK and dlg.selected_user_ids:
                for uid in dlg.selected_user_ids:
                    self._request(
                        self._invite,
                        self._calls.invite_voice_chat(self._gc_id, uid),
                        "Invitation sent.",
                    )
        finally:
            dlg.Destroy()

    def _on_copy_link(self, _event: wx.CommandEvent) -> None:
        self._copy_link_btn.Disable()
        future = self._run_async(self._calls.get_group_call_invite_link(self._gc_id))
        if future is not None:
            future.add_done_callback(lambda f: wx.CallAfter(self._copy_link_done, f))
        else:
            self._copy_link_btn.Enable()

    def _copy_link_done(self, future: Any) -> None:
        if not self or self._closing:
            return
        self._copy_link_btn.Enable()
        try:
            link = str(future.result() or "").strip()
        except Exception as exc:
            self._bus.publish_soon(SpeechAnnounceRequested(f"Could not get call link: {exc}", True))
            return
        if not link:
            self._bus.publish_soon(SpeechAnnounceRequested("Call link unavailable.", True))
            return
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(link))
            wx.TheClipboard.Close()
        self._bus.publish_soon(SpeechAnnounceRequested("Call link copied", True))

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
