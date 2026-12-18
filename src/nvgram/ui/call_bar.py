"""Global top call banner for incoming, active, and group calls in NVGram."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.media.call_service import CallService, CallSession, GroupCallSession
from nvgram.ui.media_bar import _fmt_time


class GlobalCallBar(wx.Panel):
    """Accessible global call banner docked at the top of MainFrame."""

    def __init__(
        self,
        parent: wx.Window,
        *,
        call_svc: CallService,
        client: Any,
        on_answer: Callable[[int], None],
        on_decline: Callable[[int], None],
        on_open_call: Callable[[int | None, int | None], None],
        on_toggle_mute: Callable[[int | None, int | None], None],
        on_hang_up: Callable[[int | None, int | None], None],
        on_layout_changed: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._call_svc = call_svc
        self._client = client
        self._on_answer = on_answer
        self._on_decline = on_decline
        self._on_open_call = on_open_call
        self._on_toggle_mute = on_toggle_mute
        self._on_hang_up = on_hang_up
        self._on_layout_changed = on_layout_changed

        self._active_call_id: int | None = None
        self._active_gc_id: int | None = None
        self._last_label = ""

        self.SetName("Global Call Banner")

        outer = wx.BoxSizer(wx.HORIZONTAL)
        self._status_lbl = wx.StaticText(self, label="Call")
        self._status_lbl.SetMinSize((240, -1))
        outer.Add(self._status_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 8)

        self._answer_btn = wx.Button(self, label="&Answer", size=(84, -1))
        self._answer_btn.SetName("Answer incoming call")
        self._decline_btn = wx.Button(self, label="De&cline", size=(84, -1))
        self._decline_btn.SetName("Decline incoming call")
        self._open_btn = wx.Button(self, label="&Open Call", size=(96, -1))
        self._open_btn.SetName("Open call window")
        self._mute_btn = wx.Button(self, label="&Mute", size=(80, -1))
        self._mute_btn.SetName("Toggle microphone mute")
        self._hangup_btn = wx.Button(self, label="&Hang Up", size=(88, -1))
        self._hangup_btn.SetName("End call")

        for btn in (
            self._answer_btn,
            self._decline_btn,
            self._open_btn,
            self._mute_btn,
            self._hangup_btn,
        ):
            outer.Add(btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)

        self.SetSizer(outer)

        self._answer_btn.Bind(
            wx.EVT_BUTTON,
            lambda _e: self._on_answer(self._active_call_id) if self._active_call_id is not None else None,
        )
        self._decline_btn.Bind(
            wx.EVT_BUTTON,
            lambda _e: self._on_decline(self._active_call_id) if self._active_call_id is not None else None,
        )
        self._open_btn.Bind(
            wx.EVT_BUTTON,
            lambda _e: self._on_open_call(self._active_call_id, self._active_gc_id),
        )
        self._mute_btn.Bind(
            wx.EVT_BUTTON,
            lambda _e: self._on_toggle_mute(self._active_call_id, self._active_gc_id),
        )
        self._hangup_btn.Bind(
            wx.EVT_BUTTON,
            lambda _e: self._on_hang_up(self._active_call_id, self._active_gc_id),
        )

        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda _e: self.refresh(), self._timer)
        self.Hide()

    def _peer_name(self, user_id: int) -> str:
        users = getattr(self._client, "users", {}) or {}
        u = users.get(user_id, {})
        name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
        return name or f"User {user_id}"

    def _pick_target(
        self,
    ) -> tuple[CallSession | None, GroupCallSession | None]:
        calls = getattr(self._call_svc, "calls", {}) or {}
        if calls:
            # Prefer incoming ringing call first, then active call, then first call
            for s in calls.values():
                if not s.is_outgoing and s.state in ("callStatePending", "callStateExchangingKeys"):
                    return s, None
            active_id = getattr(self._call_svc, "active_call_id", None)
            if active_id in calls:
                return calls[active_id], None
            return next(iter(calls.values())), None
        gcs = getattr(self._call_svc, "group_calls", {}) or {}
        if gcs:
            return None, next(iter(gcs.values()))
        return None, None

    def refresh(self) -> None:
        call_sess, gc_sess = self._pick_target()
        if call_sess is None and gc_sess is None:
            self._active_call_id = None
            self._active_gc_id = None
            self._timer.Stop()
            if self.IsShown():
                self.Hide()
                self._on_layout_changed()
            return

        if call_sess is not None:
            self._active_call_id = call_sess.call_id
            self._active_gc_id = None
            name = self._peer_name(call_sess.user_id)
            incoming_pending = (not call_sess.is_outgoing) and call_sess.state == "callStatePending"
            if incoming_pending:
                text = f"Incoming call from {name}"
            elif call_sess.state == "callStateReady":
                dur = _fmt_time(call_sess.duration_seconds)
                text = f"In call with {name} ({dur})" + (" [On Hold]" if call_sess.is_held else "")
            elif call_sess.is_outgoing:
                text = f"Calling {name}..."
            else:
                text = f"Connecting call with {name}..."

            self._answer_btn.Show(incoming_pending)
            self._decline_btn.Show(incoming_pending)
            self._open_btn.Show(True)
            self._mute_btn.Show(call_sess.state == "callStateReady")
            self._mute_btn.SetLabel("Un&mute" if call_sess.is_muted else "&Mute")
            self._hangup_btn.Show(not incoming_pending)
            self._hangup_btn.SetLabel("&Hang Up")
        else:
            assert gc_sess is not None
            self._active_call_id = None
            self._active_gc_id = gc_sess.group_call_id
            count = len(gc_sess.participants)
            text = f"Group Call ({count} participant{'s' if count != 1 else ''})"
            self._answer_btn.Show(False)
            self._decline_btn.Show(False)
            self._open_btn.Show(True)
            self._mute_btn.Show(True)
            self._mute_btn.SetLabel("Un&mute" if gc_sess.is_muted else "&Mute")
            self._hangup_btn.Show(True)
            self._hangup_btn.SetLabel("&Leave")

        if text != self._last_label:
            self._last_label = text
            self._status_lbl.SetLabel(text)

        was_shown = self.IsShown()
        if not was_shown:
            self.Show()
        self.Layout()
        if not was_shown:
            self._on_layout_changed()
        if not self._timer.IsRunning():
            self._timer.Start(1000)
