"""Accessible First-Launch & Telegram Login Wizard (wxPython)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram import APP_TITLE
from nvgram.core.event_bus import EventBus
from nvgram.core.events import AuthErrorEvent, AuthStage, AuthStateChanged, SpeechAnnounceRequested
from nvgram.services.auth_service import AuthService


class LoginFrame(wx.Frame):
    """Step-by-step accessible login wizard driven by AuthService events."""

    def __init__(
        self,
        bus: EventBus,
        auth: AuthService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(None, title=APP_TITLE + " — Sign In", size=(460, 320))
        self._bus = bus
        self._auth = auth
        self._run_async = run_async
        self._stage = auth.stage

        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)

        self._heading = wx.StaticText(panel, label="Connecting to Telegram...")
        font = self._heading.GetFont()
        font.MakeBold()
        font.SetPointSize(font.GetPointSize() + 2)
        self._heading.SetFont(font)
        root.Add(self._heading, 0, wx.ALL | wx.EXPAND, 12)

        self._status_label = wx.StaticText(panel, label="")
        root.Add(self._status_label, 0, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)

        # Credentials fields (API ID + API Hash)
        self._creds_panel = wx.Panel(panel)
        creds_sizer = wx.FlexGridSizer(2, 2, 8, 8)
        creds_sizer.AddGrowableCol(1, 1)
        creds_sizer.Add(wx.StaticText(self._creds_panel, label="API &ID:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._api_id_ctrl = wx.TextCtrl(self._creds_panel)
        self._api_id_ctrl.SetName("Telegram API ID")
        creds_sizer.Add(self._api_id_ctrl, 1, wx.EXPAND)
        creds_sizer.Add(wx.StaticText(self._creds_panel, label="API &Hash:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._api_hash_ctrl = wx.TextCtrl(self._creds_panel, style=wx.TE_PASSWORD)
        self._api_hash_ctrl.SetName("Telegram API Hash")
        creds_sizer.Add(self._api_hash_ctrl, 1, wx.EXPAND)
        self._creds_panel.SetSizer(creds_sizer)
        root.Add(self._creds_panel, 0, wx.ALL | wx.EXPAND, 12)

        # Single input field (Phone / OTP / 2FA Password)
        self._input_panel = wx.Panel(panel)
        input_sizer = wx.BoxSizer(wx.VERTICAL)
        self._input_label = wx.StaticText(self._input_panel, label="Phone Number:")
        self._input_ctrl = wx.TextCtrl(self._input_panel, style=wx.TE_PROCESS_ENTER)
        self._password_ctrl = wx.TextCtrl(
            self._input_panel, style=wx.TE_PASSWORD | wx.TE_PROCESS_ENTER
        )
        self._password_ctrl.Hide()
        input_sizer.Add(self._input_label, 0, wx.BOTTOM, 4)
        input_sizer.Add(self._input_ctrl, 0, wx.EXPAND)
        input_sizer.Add(self._password_ctrl, 0, wx.EXPAND)
        self._input_panel.SetSizer(input_sizer)
        root.Add(self._input_panel, 0, wx.ALL | wx.EXPAND, 12)

        # Action buttons
        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._qr_btn = wx.Button(panel, label="Login via &QR")
        self._next_btn = wx.Button(panel, label="&Next")
        self._next_btn.SetDefault()
        btn_sizer.Add(self._qr_btn, 0, wx.RIGHT, 8)
        btn_sizer.AddStretchSpacer()
        btn_sizer.Add(self._next_btn, 0)
        root.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 12)

        panel.SetSizer(root)
        self.Centre()

        self._next_btn.Bind(wx.EVT_BUTTON, self._on_next)
        self._qr_btn.Bind(wx.EVT_BUTTON, self._on_qr)
        self._input_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_next)
        self._password_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_next)

        self._unsubs = [
            self._bus.subscribe_ui(AuthStateChanged, self._on_auth_state),
            self._bus.subscribe_ui(AuthErrorEvent, self._on_auth_error),
        ]
        self.Bind(wx.EVT_CLOSE, self._on_close)
        # Re-read auth.stage after subscribing so transitions that occurred while
        # widgets were being constructed are never missed.
        self._stage = self._auth.stage
        self._apply_stage(AuthStateChanged(stage=self._stage))

    def _on_close(self, event: wx.CloseEvent) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        event.Skip()

    def _on_auth_state(self, event: AuthStateChanged) -> None:
        self._apply_stage(event)

    def _on_auth_error(self, event: AuthErrorEvent) -> None:
        self._status_label.SetLabel(f"Error: {event.message}")
        self._next_btn.Enable(True)
        self._run_async(self._bus.publish(SpeechAnnounceRequested(f"Error: {event.message}", True)))

    def _apply_stage(self, event: AuthStateChanged) -> None:
        self._stage = event.stage
        self._next_btn.Enable(True)
        self._status_label.SetLabel("")
        self._creds_panel.Hide()
        self._input_panel.Hide()
        self._qr_btn.Hide()

        match event.stage:
            case AuthStage.INITIALIZING:
                self._heading.SetLabel("Loading...")
                self._status_label.SetLabel("Connecting to Telegram, please wait...")
                self._next_btn.Enable(False)

            case AuthStage.NEED_CREDENTIALS:
                self._heading.SetLabel("First Launch — Enter Telegram API Credentials")
                self._status_label.SetLabel("Obtain API ID and Hash from my.telegram.org")
                self._creds_panel.Show()
                self._next_btn.SetLabel("&Next")
                self._api_id_ctrl.SetFocus()

            case AuthStage.WAIT_PHONE_NUMBER:
                self._heading.SetLabel("Enter Your Mobile Number")
                self._input_label.SetLabel("&Phone Number (with country code, e.g. +1...):")
                self._input_ctrl.SetValue("")
                self._input_ctrl.Show()
                self._password_ctrl.Hide()
                self._input_panel.Show()
                self._qr_btn.Show()
                self._next_btn.SetLabel("&Next")
                self._input_ctrl.SetFocus()

            case AuthStage.WAIT_CODE:
                self._heading.SetLabel("Enter Verification Code (OTP)")
                self._input_label.SetLabel("&Verification Code:")
                self._input_ctrl.SetValue("")
                self._input_ctrl.Show()
                self._password_ctrl.Hide()
                self._input_panel.Show()
                self._next_btn.SetLabel("&Verify")
                self._input_ctrl.SetFocus()

            case AuthStage.WAIT_PASSWORD:
                self._heading.SetLabel("Two-Step Verification")
                hint = f" (Hint: {event.hint})" if event.hint else ""
                self._input_label.SetLabel(f"2FA &Password{hint}:")
                self._password_ctrl.SetValue("")
                self._input_ctrl.Hide()
                self._password_ctrl.Show()
                self._input_panel.Show()
                self._next_btn.SetLabel("&Sign In")
                self._password_ctrl.SetFocus()

            case AuthStage.WAIT_QR_CONFIRMATION:
                self._heading.SetLabel("Scan QR Link on Another Device")
                self._status_label.SetLabel(event.qr_link)
                self._next_btn.Enable(False)

        self.Layout()
        self._run_async(
            self._bus.publish(SpeechAnnounceRequested(self._heading.GetLabel(), False))
        )

    def _on_qr(self, _event: wx.CommandEvent) -> None:
        self._run_async(self._auth.request_qr_login())

    def _on_next(self, _event: wx.CommandEvent) -> None:
        self._next_btn.Enable(False)
        match self._stage:
            case AuthStage.NEED_CREDENTIALS:
                raw_id = self._api_id_ctrl.GetValue().strip()
                api_hash = self._api_hash_ctrl.GetValue().strip()
                if not raw_id.isdigit() or not api_hash:
                    self._status_label.SetLabel("Please enter a valid numeric API ID and API Hash.")
                    self._next_btn.Enable(True)
                    return
                self._run_async(self._auth.submit_credentials(int(raw_id), api_hash))

            case AuthStage.WAIT_PHONE_NUMBER:
                self._run_async(self._auth.submit_phone(self._input_ctrl.GetValue()))

            case AuthStage.WAIT_CODE:
                self._run_async(self._auth.submit_code(self._input_ctrl.GetValue()))

            case AuthStage.WAIT_PASSWORD:
                self._run_async(self._auth.submit_password(self._password_ctrl.GetValue()))
