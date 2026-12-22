"""Accessible audio-only P2P Call dialog with E2EE verification emojis and device selection."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import CallStateChanged, SpeechAnnounceRequested
from nvgram.media.call_service import CallService
from nvgram.services.client_service import ClientService
from nvgram.core.user_message import plain


class AddPeopleToCallDialog(wx.Dialog):
    """Multi-select contact & global username search dialog for adding people to a call."""

    def __init__(
        self,
        parent: wx.Window | None,
        client: ClientService,
        excluded_ids: set[int] | None = None,
        search_fn: Callable[[str], Any] | None = None,
    ) -> None:
        super().__init__(parent, title="Add People to Call", size=(460, 440))
        self._client = client
        self._excluded = set(excluded_ids or ())
        self._search_fn = search_fn
        self._selected: dict[int, str] = {}
        self._extra_users: dict[int, str] = {}
        self._visible_rows: list[tuple[int, str]] = []
        self._search_timer: wx.CallLater | None = None
        self._search_seq = 0

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(wx.StaticText(self, label="&Search contacts or @username:"), 0, wx.LEFT | wx.TOP | wx.RIGHT, 12)
        self._search = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self._search.SetName("Search contacts or username")
        self._search.SetHint("Type a name or @username...")
        root.Add(self._search, 0, wx.ALL | wx.EXPAND, 12)

        self._list = wx.CheckListBox(self)
        self._list.SetName("People to add")
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)

        btns = wx.BoxSizer(wx.HORIZONTAL)
        self._add_btn = wx.Button(self, wx.ID_OK, label="Select people to add")
        self._add_btn.Disable()
        cancel_btn = wx.Button(self, wx.ID_CANCEL, label="Cancel")
        btns.AddStretchSpacer(1)
        btns.Add(self._add_btn, 0, wx.RIGHT, 8)
        btns.Add(cancel_btn, 0)
        root.Add(btns, 0, wx.ALL | wx.EXPAND, 12)

        self.SetSizer(root)
        self.CentreOnParent()

        self._search.Bind(wx.EVT_TEXT, self._on_search_text)
        self._search.Bind(wx.EVT_TEXT_ENTER, lambda _e: self._list.SetFocus())
        self._list.Bind(wx.EVT_CHECKLISTBOX, self._on_check)
        self._populate()
        self._search.SetFocus()

    @property
    def selected_user_ids(self) -> list[int]:
        return list(self._selected.keys())

    def _known_users(self) -> list[tuple[int, str]]:
        seen: dict[int, str] = {}
        my_id = getattr(self._client, "my_user_id", 0)
        for uid, u in getattr(self._client, "users", {}).items():
            if uid in self._excluded or uid == my_id or u.get("type", {}).get("@type") == "userTypeBot":
                continue
            name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or f"User {uid}"
            uname = (u.get("usernames") or {}).get("active_usernames") or []
            label = f"{name} (@{uname[0]})" if uname else name
            seen[int(uid)] = label
        for uid, label in self._extra_users.items():
            if uid not in self._excluded and uid != my_id and uid not in seen:
                seen[uid] = label
        return sorted(seen.items(), key=lambda item: item[1].lower())

    def _populate(self) -> None:
        query = self._search.GetValue().strip().lstrip("@").lower()
        rows = [
            (uid, label)
            for uid, label in self._known_users()
            if not query or query in label.lower()
        ]
        self._visible_rows = rows
        self._list.Set([label for _, label in rows])
        for idx, (uid, _) in enumerate(rows):
            self._list.Check(idx, uid in self._selected)
        self._update_action_label()

    def _on_check(self, event: wx.CommandEvent) -> None:
        idx = event.GetInt()
        if 0 <= idx < len(self._visible_rows):
            uid, label = self._visible_rows[idx]
            short_name = label.split(" (@", 1)[0]
            if self._list.IsChecked(idx):
                self._selected[uid] = short_name
            else:
                self._selected.pop(uid, None)
            self._update_action_label()

    def _update_action_label(self) -> None:
        count = len(self._selected)
        if count == 0:
            self._add_btn.SetLabel("Select people to add")
            self._add_btn.Disable()
            return
        names = list(self._selected.values())
        if count <= 3:
            text = f"Add {', '.join(names)} to call"
        else:
            text = f"Add {count} people to call"
        self._add_btn.SetLabel(text)
        self._add_btn.Enable()
        self.Layout()

    def _on_search_text(self, _event: wx.CommandEvent) -> None:
        self._populate()
        if self._search_timer is not None and self._search_timer.IsRunning():
            self._search_timer.Stop()
        query = self._search.GetValue().strip()
        if self._search_fn is not None and len(query) >= 2:
            self._search_seq += 1
            seq = self._search_seq
            self._search_timer = wx.CallLater(250, self._trigger_remote_search, query, seq)

    def _trigger_remote_search(self, query: str, seq: int) -> None:
        if not self or seq != self._search_seq or self._search_fn is None:
            return
        res = self._search_fn(query)
        if isinstance(res, list):
            self.apply_remote_results(res, seq)

    def apply_remote_results(self, users: list[tuple[int, str]], seq: int | None = None) -> None:
        if not self or (seq is not None and seq != self._search_seq):
            return
        changed = False
        for uid, label in users:
            if uid not in self._excluded and uid not in self._extra_users:
                self._extra_users[uid] = label
                changed = True
        if changed:
            self._populate()


class _CallAudioSettingsDialog(wx.Dialog):
    """Modal audio device selector opened from the Call window's Audio Settings button."""

    def __init__(self, parent: wx.Window, calls: CallService) -> None:
        super().__init__(parent, title="Audio Settings", size=(420, -1))
        self._calls = calls
        self._mics, self._speakers = calls.list_audio_devices()
        selected = calls.selected_devices

        root = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(2, 2, 8, 10)
        grid.AddGrowableCol(1, 1)

        grid.Add(wx.StaticText(self, label="&Microphone:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._mic_choice = wx.Choice(self, choices=[m[0] for m in self._mics] or ["Default"])
        self._mic_choice.SetName("Microphone")
        self._mic_choice.SetSelection(
            next((i for i, (_, key) in enumerate(self._mics) if key == selected[0]), 0)
        )
        grid.Add(self._mic_choice, 1, wx.EXPAND)

        grid.Add(wx.StaticText(self, label="S&peaker:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._spk_choice = wx.Choice(self, choices=[s[0] for s in self._speakers] or ["Default"])
        self._spk_choice.SetName("Speaker")
        self._spk_choice.SetSelection(
            next((i for i, (_, key) in enumerate(self._speakers) if key == selected[1]), 0)
        )
        grid.Add(self._spk_choice, 1, wx.EXPAND)

        root.Add(grid, 0, wx.ALL | wx.EXPAND, 12)
        root.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.EXPAND, 10)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        self.SetSizerAndFit(root)
        self.CentreOnParent()

    def _on_ok(self, _event: wx.CommandEvent) -> None:
        mic_idx = self._mic_choice.GetSelection()
        spk_idx = self._spk_choice.GetSelection()
        mic_meta = self._mics[mic_idx][1] if 0 <= mic_idx < len(self._mics) else ""
        spk_meta = self._speakers[spk_idx][1] if 0 <= spk_idx < len(self._speakers) else ""
        self._calls.set_audio_devices(mic_meta, spk_meta)
        self.EndModal(wx.ID_OK)


class CallDialog(wx.Frame):
    """Dedicated OS window for E2EE Audio Calls with verification emojis & audio settings."""

    def __init__(
        self,
        parent: wx.Window | None,
        bus: EventBus,
        calls: CallService,
        client: ClientService,
        run_async: Callable[[Any], None],
        call_id: int | None = None,
        on_closed: Callable[[int], Any] | None = None,
        on_add: Callable[..., None] | None = None,
        on_audio: Callable[..., None] | None = None,
    ) -> None:
        super().__init__(None, title="NVGram — Audio Call", size=(520, 260))
        self._bus = bus
        self._calls = calls
        self._client = client
        self._run_async = run_async
        # Pin the window to one call: with two calls ringing, "Accept" must act
        # on the call this window belongs to, not on whatever call is first.
        self._call_id = call_id
        self._on_closed = on_closed
        self._announced_emojis = False
        self._ended = False
        self._closing = False

        panel = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self._waiting_for_session = True
        self._status = wx.StaticText(panel, label="Connecting...")
        status_font = self._status.GetFont()
        status_font.MakeBold()
        status_font.SetPointSize(status_font.GetPointSize() + 1)
        self._status.SetFont(status_font)
        sizer.Add(self._status, 0, wx.ALL | wx.EXPAND, 12)

        self._elapsed = wx.StaticText(panel, label="Duration 00:00")
        sizer.Add(self._elapsed, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self._e2ee_btn = wx.Button(
            panel,
            label="🔒 Encryption...",
        )
        self._e2ee_btn.SetName("End-to-End Encryption Verification")
        self._e2ee_btn.Bind(wx.EVT_BUTTON, self._on_e2ee_clicked)
        sizer.Add(self._e2ee_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self._sys_audio_cb = wx.CheckBox(panel, label="Share &system audio")
        self._sys_audio_cb.SetName("Share system audio")
        self._sys_audio_cb.SetValue(bool(getattr(self._calls, "system_audio_enabled", False)))
        self._sys_audio_cb.Bind(wx.EVT_CHECKBOX, self._on_system_audio_toggle)
        sizer.Add(self._sys_audio_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        sizer.AddStretchSpacer(1)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self._accept_btn = wx.Button(panel, label="Accept")
        self._mute_btn = wx.Button(panel, label="Mute")
        self._audio_btn = wx.Button(panel, label="Audio Settings…")
        self._add_btn = wx.Button(panel, label="Add…")
        self._merge_btn = wx.Button(panel, label="Merge Calls")
        self._hangup_btn = wx.Button(panel, label="Leave")
        self._on_add = on_add
        self._add_btn.Bind(wx.EVT_BUTTON, lambda e: self.perform_action("add"))
        self._merge_btn.Bind(wx.EVT_BUTTON, self._on_merge_toggle)
        self._audio_btn.Bind(wx.EVT_BUTTON, self._on_audio_settings)
        for b in (
            self._accept_btn,
            self._mute_btn,
            self._audio_btn,
            self._add_btn,
            self._merge_btn,
            self._hangup_btn,
        ):
            row.Add(b, 1, wx.RIGHT, 6)
        sizer.Add(row, 0, wx.ALL | wx.EXPAND, 12)
        panel.SetSizer(sizer)
        self.Centre()

        self._accept_btn.Bind(wx.EVT_BUTTON, self._on_accept)
        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_mute)
        self._hangup_btn.Bind(wx.EVT_BUTTON, self._on_hangup)
        self._unsub = self._bus.subscribe_ui(CallStateChanged, self._on_call_state)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._tick, self._timer)
        self._timer.Start(1000)
        self._refresh()

    def _on_close(self, event: wx.CloseEvent) -> None:
        if self._closing:
            event.Skip()
            return
        self._closing = True
        self._timer.Stop()
        self._unsub()
        if not self._ended:
            cid = self._call_id if self._call_id is not None else self._current_call_id()
            if cid is not None:
                self._run_async(self._calls.hang_up(cid))
        cb = self._on_closed
        self._on_closed = None
        if cb is not None and self._call_id is not None:
            cb(self._call_id)
        event.Skip()

    def _tick(self, _event: wx.TimerEvent) -> None:
        if self._closing:
            return
        session = self._calls.calls.get(self._current_call_id())
        if session is None:
            return
        minutes, seconds = divmod(session.duration_seconds, 60)
        self._elapsed.SetLabel(f"Duration {minutes:02d}:{seconds:02d}")
        # Another call can put this one on hold or resume it.
        ready_count = sum(1 for c in self._calls.calls.values() if c.state == "callStateReady")
        self._add_btn.Enable(bool(self._on_add) and session.state == "callStateReady")
        self._merge_btn.SetLabel("Split Calls" if self._calls.is_merged else "&Merge Calls")
        self._merge_btn.Enable(self._calls.is_merged or ready_count >= 2)
        if self._waiting_for_session:
            self._refresh()

    def _on_key(self, event: wx.KeyEvent) -> None:
        if event.GetModifiers() != wx.MOD_CONTROL:
            event.Skip()
            return
        key = event.GetKeyCode()
        action = {ord("N"): "add", ord("A"): "answer", ord("M"): "toggle",
                  ord("E"): "hangup", ord("D"): "status"}.get(key)
        if action:
            self.perform_action(action)
        else:
            event.Skip()

    def perform_action(self, action: str) -> None:
        if self._closing:
            return
        session = self._calls.calls.get(self._current_call_id())
        if session is None:
            return
        self._refresh()
        if action == "focus":
            self.Iconize(False)
            self.Raise()
        elif action == "add" and self._add_btn.IsEnabled() and self._on_add:
            self._on_add(self)
        elif action == "status":
            self._tick(None)
            mic = "Muted" if session.is_muted else "Unmuted"
            self._bus.publish_soon(SpeechAnnounceRequested(
                f"{self._status.GetLabel()}. {self._elapsed.GetLabel()}. {mic}.", True
            ))
        elif action == "answer" and self._accept_btn.IsEnabled():
            self._on_accept(None)
        elif action in ("toggle", "mute", "unmute") and self._mute_btn.IsEnabled():
            if action == "toggle" or session.is_muted != (action == "mute"):
                self._on_mute(None)
        elif action == "hangup" or (action == "decline" and self._accept_btn.IsEnabled()):
            self.Close()

    def _on_e2ee_clicked(self, _event: wx.CommandEvent) -> None:
        cid = self._current_call_id()
        sess = self._calls.calls.get(cid) if cid is not None else None
        emojis = " ".join(sess.emojis) if sess and sess.emojis else ""
        if sess and emojis:
            name = self._client.users.get(sess.user_id, {}).get("first_name", f"User {sess.user_id}")
            msg = (
                f"🔒 {emojis}\n\n"
                f"Check with {name}. If both sides are showing the same emojis, "
                "you are good to go — this call is guaranteed 100% end-to-end encrypted, "
                "and you can talk privately and freely."
            )
        else:
            msg = "Waiting for end-to-end encryption verification emojis..."
        wx.MessageBox(msg, "End-to-End Encryption", wx.OK | wx.ICON_INFORMATION, self)

    def _on_audio_settings(self, _event: wx.CommandEvent) -> None:
        with _CallAudioSettingsDialog(self, self._calls) as dlg:
            dlg.ShowModal()

    def _on_system_audio_toggle(self, _event: wx.CommandEvent) -> None:
        want = bool(self._sys_audio_cb.GetValue())
        actual = bool(self._calls.set_system_audio_enabled(want))
        if actual != want:
            self._sys_audio_cb.SetValue(actual)

    def _on_call_state(self, event: CallStateChanged) -> None:
        if self._closing:
            return
        if self._call_id is not None and event.call_id != self._call_id:
            return
        if event.state in ("callStateDiscarded", "callStateError"):
            self._ended = True
            self.Close()
            return
        self._refresh()
        if event.emojis and not self._announced_emojis:
            self._announced_emojis = True
            self._run_async(
                self._bus.publish(
                    SpeechAnnounceRequested(
                        f"Call encrypted. Verification emojis: {' '.join(event.emojis)}",
                        False,
                    )
                )
            )

    def _current_call_id(self) -> int | None:
        if self._call_id is not None:
            return self._call_id if self._call_id in self._calls.calls else None
        return self._calls.active_call_id or next(iter(self._calls.calls), None)

    def _refresh(self) -> None:
        cid = self._current_call_id()
        if cid is None or cid not in self._calls.calls:
            self._add_btn.Disable()
            self._accept_btn.Disable()
            self._mute_btn.Disable()
            return
        self._waiting_for_session = False
        sess = self._calls.calls[cid]
        name = self._client.users.get(sess.user_id, {}).get("first_name", f"User {sess.user_id}")
        held = " (On Hold)" if sess.is_held else ""
        merged = ""
        if self._calls.is_merged:
            merged = f" — Merged {len(self._calls.calls) + 1}-way call"
        status_text = self._format_status(sess)
        self.SetTitle(f"{name} — Audio Call")
        self._status.SetLabel(f"Audio Call with {name} — {status_text}{held}{merged}")
        if sess.emojis:
            emojis = " ".join(sess.emojis)
            self._e2ee_btn.SetLabel(f"🔒 {emojis}")
            self._e2ee_btn.SetName(emojis)
        else:
            self._e2ee_btn.SetLabel("🔒 Encryption...")
            self._e2ee_btn.SetName("Waiting for encryption verification emojis")
        incoming = not sess.is_outgoing and sess.state == "callStatePending"
        self._accept_btn.Show(incoming)
        self._accept_btn.Enable(incoming)
        self._hangup_btn.SetLabel("Decline" if incoming else "&Leave")
        ready_count = sum(1 for c in self._calls.calls.values() if c.state == "callStateReady")
        self._add_btn.Show(bool(self._on_add))
        self._add_btn.Enable(bool(self._on_add) and sess.state == "callStateReady")
        self._merge_btn.SetLabel("Split Calls" if self._calls.is_merged else "&Merge Calls")
        self._merge_btn.Enable(self._calls.is_merged or ready_count >= 2)
        self._mute_btn.Enable(sess.state == "callStateReady")
        self._mute_btn.SetLabel("Unmute" if sess.is_muted else "M&ute")
        sys_avail = getattr(self._calls, "system_audio_available", True)
        self._sys_audio_cb.Enable(sess.state == "callStateReady" and bool(sys_avail))
        self._sys_audio_cb.SetValue(bool(getattr(self._calls, "system_audio_enabled", False)))
        self.Layout()

    @staticmethod
    def _format_status(sess: Any) -> str:
        if sess.webrtc_state == "CONNECTED" and sess.state == "callStateReady":
            return "Connected"
        if sess.webrtc_state in ("FAILED", "TIMEOUT"):
            return "Connection failed"
        match sess.state:
            case "callStatePending":
                return "Ringing..." if sess.is_outgoing else "Incoming call..."
            case "callStateExchangingKeys":
                return "Exchanging encryption keys..."
            case "callStateReady":
                return "Connecting audio..."
            case "callStateHangingUp":
                return "Hanging up..."
            case "callStateDiscarded":
                return "Call ended"
            case "callStateError":
                return "Call error"
            case _:
                return str(sess.state)

    def _on_accept(self, _e: wx.CommandEvent) -> None:
        cid = self._current_call_id()
        if cid is not None:
            self._accept_btn.Disable()
            future = self._run_async(self._calls.accept_call(cid))
            if future is not None:
                future.add_done_callback(lambda f: wx.CallAfter(self._answer_done, f))

    def _answer_done(self, future):
        if not self or self._closing:
            return
        try:
            future.result()
        except Exception as exc:
            self._refresh_if_open()
            self._bus.publish_soon(SpeechAnnounceRequested(f"Answer failed. {plain(exc)}", True))

    def _on_mute(self, _e: wx.CommandEvent) -> None:
        cid = self._current_call_id()
        if cid is not None and cid in self._calls.calls:
            muted = not self._calls.calls[cid].is_muted
            self._calls.set_muted(cid, muted)
            self._bus.publish_soon(SpeechAnnounceRequested("Muted" if muted else "Unmuted", True))
            self._refresh()

    def _refresh_if_open(self) -> None:
        if self:
            self._refresh()

    def _on_merge_toggle(self, _e: wx.CommandEvent) -> None:
        coro = self._calls.split_calls() if self._calls.is_merged else self._calls.merge_calls()
        future = self._run_async(coro)
        if future is not None:
            future.add_done_callback(lambda f: wx.CallAfter(self._merge_done, f))

    def _merge_done(self, future: Any) -> None:
        if not self or self._closing:
            return
        try:
            future.result()
        except Exception as exc:
            self._bus.publish_soon(SpeechAnnounceRequested(f"Merge failed. {plain(exc)}", True))
        self._refresh()

    def _on_hangup(self, _e: wx.CommandEvent) -> None:
        self.Close()
