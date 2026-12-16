"""Accessible audio-only P2P Call dialog with E2EE verification emojis and device selection."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import CallStateChanged, SpeechAnnounceRequested
from nvgram.media.call_service import CallService
from nvgram.services.client_service import ClientService


class CallDialog(wx.Frame):
    """Dedicated OS window for E2EE Audio Calls with verification emojis & device selection."""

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
        super().__init__(None, title="NVGram — End-to-End Encrypted Audio Call", size=(560, 370))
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
        sizer.Add(self._status, 0, wx.ALL | wx.EXPAND, 10)

        self._elapsed = wx.StaticText(panel, label="Duration 00:00")
        sizer.Add(self._elapsed, 0, wx.LEFT | wx.BOTTOM, 10)
        self._e2ee_label = wx.StaticText(
            panel,
            label="🔒 End-to-End Encrypted (waiting for verification emojis...)",
        )
        sizer.Add(self._e2ee_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

        # Microphone & Speaker selection
        self._mics, self._speakers = self._calls.list_audio_devices()
        dev_grid = wx.FlexGridSizer(2, 2, 6, 8)
        dev_grid.AddGrowableCol(1, 1)
        dev_grid.Add(wx.StaticText(panel, label="&Microphone:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._mic_choice = wx.Choice(panel, choices=[m[0] for m in self._mics] or ["Default"])
        self._mic_choice.SetName("Microphone")
        selected = self._calls.selected_devices
        self._mic_choice.SetSelection(next(
            (i for i, (_, key) in enumerate(self._mics) if key == selected[0]), 0
        ))
        dev_grid.Add(self._mic_choice, 1, wx.EXPAND)

        dev_grid.Add(wx.StaticText(panel, label="S&peaker:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._spk_choice = wx.Choice(panel, choices=[s[0] for s in self._speakers] or ["Default"])
        self._spk_choice.SetName("Speaker")
        self._spk_choice.SetSelection(next(
            (i for i, (_, key) in enumerate(self._speakers) if key == selected[1]), 0
        ))
        dev_grid.Add(self._spk_choice, 1, wx.EXPAND)
        sizer.Add(dev_grid, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self._accept_btn = wx.Button(panel, label="&Accept")
        self._mute_btn = wx.Button(panel, label="M&ute")
        self._hold_btn = wx.Button(panel, label="H&old")
        self._hangup_btn = wx.Button(panel, label="&Hang Up")
        self._add_btn = wx.Button(panel, label="Add &call…")
        self._on_add = on_add
        self._add_btn.Bind(wx.EVT_BUTTON, lambda e: self.perform_action("add"))
        for b in (self._add_btn, self._accept_btn, self._mute_btn, self._hold_btn, self._hangup_btn):
            row.Add(b, 1, wx.RIGHT, 6)
        sizer.Add(row, 0, wx.ALL | wx.EXPAND, 10)
        sizer.Add(wx.StaticText(panel, label="Ctrl+A answer, Ctrl+M mute, Ctrl+H hold, Ctrl+N add call, Ctrl+D status, Ctrl+E end"),
                  0, wx.LEFT | wx.BOTTOM, 10)
        if on_audio:
            audio = wx.Button(panel, label="Noise &filters and diagnostics…")
            audio.Bind(wx.EVT_BUTTON, on_audio)
            sizer.Add(audio, 0, wx.ALL, 8)
        panel.SetSizer(sizer)
        self.Centre()

        self._mic_choice.Bind(wx.EVT_CHOICE, self._on_device_changed)
        self._spk_choice.Bind(wx.EVT_CHOICE, self._on_device_changed)
        self._accept_btn.Bind(wx.EVT_BUTTON, self._on_accept)
        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_mute)
        self._hold_btn.Bind(wx.EVT_BUTTON, self._on_hold)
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
        self._add_btn.Enable(bool(self._on_add) and session.state == "callStateReady" and len(self._calls.calls) == 1)
        if self._waiting_for_session or self._hold_btn.GetLabelText() != ("Resume" if session.is_held else "Hold"):
            self._refresh()

    def _on_key(self, event: wx.KeyEvent) -> None:
        if event.GetModifiers() != wx.MOD_CONTROL:
            event.Skip()
            return
        key = event.GetKeyCode()
        action = {ord("N"): "add", ord("A"): "answer", ord("M"): "toggle", ord("H"): "hold",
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
        elif action == "hold" and self._hold_btn.IsEnabled():
            self._on_hold(None)
        elif action == "hangup" or (action == "decline" and self._accept_btn.IsEnabled()):
            self.Close()

    def _on_device_changed(self, _event: wx.CommandEvent) -> None:
        mic_idx = self._mic_choice.GetSelection()
        spk_idx = self._spk_choice.GetSelection()
        mic_meta = self._mics[mic_idx][1] if 0 <= mic_idx < len(self._mics) else ""
        spk_meta = self._speakers[spk_idx][1] if 0 <= spk_idx < len(self._speakers) else ""
        self._calls.set_audio_devices(mic_meta, spk_meta)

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
            self._hold_btn.Disable()
            self._mute_btn.Disable()
            return
        self._waiting_for_session = False
        sess = self._calls.calls[cid]
        name = self._client.users.get(sess.user_id, {}).get("first_name", f"User {sess.user_id}")
        held = " (On Hold)" if sess.is_held else ""
        status_text = self._format_status(sess)
        self._status.SetLabel(f"Audio Call with {name} — {status_text}{held}")
        if sess.emojis:
            self._e2ee_label.SetLabel(
                f"🔒 100% End-to-End Encrypted — Emojis: {' '.join(sess.emojis)}"
            )
        incoming = not sess.is_outgoing and sess.state == "callStatePending"
        self._accept_btn.Enable(incoming)
        self._hangup_btn.SetLabel("&Decline" if incoming else "&Hang Up")
        self._add_btn.Enable(bool(self._on_add) and sess.state == "callStateReady" and len(self._calls.calls) == 1)
        self._hold_btn.Enable(sess.state == "callStateReady")
        self._hold_btn.SetLabel("&Resume" if sess.is_held else "H&old")
        self._mute_btn.Enable(not sess.is_held and sess.state == "callStateReady")
        self._mute_btn.SetLabel("&Unmute" if sess.is_muted else "M&ute")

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
            self._bus.publish_soon(SpeechAnnounceRequested(f"Answer failed. {exc}", True))

    def _on_mute(self, _e: wx.CommandEvent) -> None:
        cid = self._current_call_id()
        if cid is not None and cid in self._calls.calls:
            muted = not self._calls.calls[cid].is_muted
            self._calls.set_muted(cid, muted)
            self._bus.publish_soon(SpeechAnnounceRequested("Muted" if muted else "Unmuted", True))
            self._refresh()

    def _on_hold(self, _e: wx.CommandEvent) -> None:
        cid = self._current_call_id()
        if cid is not None:
            self._run_async(self._change_hold(cid))

    async def _change_hold(self, cid: int) -> None:
        session = self._calls.calls.get(cid)
        if session is None:
            return
        if session.is_held:
            await self._calls.switch_call(cid)
        else:
            await self._calls.hold_call(cid)
        wx.CallAfter(self._refresh_if_open)
        await self._bus.publish(SpeechAnnounceRequested(
            "Call on hold" if session.is_held else "Call resumed", True
        ))

    def _refresh_if_open(self) -> None:
        if self:
            self._refresh()

    def _on_hangup(self, _e: wx.CommandEvent) -> None:
        self.Close()
