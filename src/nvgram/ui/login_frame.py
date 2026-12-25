"""Accessible First-Launch & Telegram Login Wizard (wxPython)."""

from __future__ import annotations

import io
import locale
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import phonenumbers
import pycountry
import segno
import wx

from nvgram import APP_TITLE
from nvgram.core.event_bus import EventBus
from nvgram.core.events import AuthErrorEvent, AuthStage, AuthStateChanged, SpeechAnnounceRequested
from nvgram.services.auth_service import AuthService
from nvgram.core.user_message import plain


def get_all_country_dial_codes() -> list[tuple[str, str, str]]:
    """Return sorted ``(iso2, country_name, dial_code)`` for all international regions."""
    entries: list[tuple[str, str, str]] = []
    for region in phonenumbers.SUPPORTED_REGIONS:
        dial = phonenumbers.country_code_for_region(region)
        if not dial:
            continue
        country = pycountry.countries.get(alpha_2=region)
        if country is None:
            continue
        name = getattr(country, "common_name", None) or country.name
        entries.append((region, name, f"+{dial}"))
    entries.sort(key=lambda item: item[1].casefold())
    return entries


def detect_country_iso2() -> str | None:
    """Detect the user's 2-letter country code from OS timezone or locale."""
    tz = os.environ.get("TZ", "").strip()
    if not tz:
        localtime = Path("/etc/localtime")
        if localtime.is_symlink():
            target = str(localtime.resolve())
            if "/zoneinfo/" in target:
                tz = target.split("/zoneinfo/", 1)[1]
    if tz:
        zone_tab = Path("/usr/share/zoneinfo/zone1970.tab")
        if zone_tab.is_file():
            for raw_line in zone_tab.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not raw_line or raw_line.startswith("#"):
                    continue
                parts = raw_line.split("\t")
                if len(parts) >= 3 and parts[2] == tz:
                    return parts[0].split(",", 1)[0].strip().upper()

    for candidate in (
        locale.getlocale()[0],
        os.environ.get("LC_ALL"),
        os.environ.get("LANG"),
    ):
        if not candidate:
            continue
        code_part = candidate.split(".", 1)[0].split("@", 1)[0]
        if "_" in code_part:
            region = code_part.split("_", 1)[1].upper()
            if region in phonenumbers.SUPPORTED_REGIONS:
                return region
    return None


def _render_qr_bitmap(qr_link: str, size: int = 240) -> wx.Bitmap:
    """Render *qr_link* into a crisp high-contrast ``wx.Bitmap`` for scanning."""
    qr = segno.make(qr_link, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=2, dark="#000000", light="#ffffff")
    buf.seek(0)
    img = wx.Image(buf, wx.BITMAP_TYPE_PNG)
    if img.IsOk():
        img = img.Scale(size, size, wx.IMAGE_QUALITY_NEAREST)
        return wx.Bitmap(img)
    return wx.Bitmap(size, size)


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
        self._countries = get_all_country_dial_codes()
        self._country_label = wx.StaticText(self._input_panel, label="&Country:")
        country_choices = [f"{name} ({dial})" for _iso, name, dial in self._countries] + [
            "Custom / Other (+...)"
        ]
        self._country_choice = wx.Choice(self._input_panel, choices=country_choices)
        self._country_choice.SetName("Country / Dial Code")
        detected_iso = detect_country_iso2()
        default_idx = next(
            (i for i, (iso, _, _) in enumerate(self._countries) if iso == detected_iso),
            len(self._countries),
        )
        self._country_choice.SetSelection(default_idx)
        self._input_label = wx.StaticText(self._input_panel, label="Phone Number:")
        self._input_ctrl = wx.TextCtrl(self._input_panel, style=wx.TE_PROCESS_ENTER)
        self._password_ctrl = wx.TextCtrl(
            self._input_panel, style=wx.TE_PASSWORD | wx.TE_PROCESS_ENTER
        )
        self._password_ctrl.Hide()
        input_sizer.Add(self._country_label, 0, wx.BOTTOM, 4)
        input_sizer.Add(self._country_choice, 0, wx.BOTTOM | wx.EXPAND, 8)
        input_sizer.Add(self._input_label, 0, wx.BOTTOM, 4)
        input_sizer.Add(self._input_ctrl, 0, wx.EXPAND)
        input_sizer.Add(self._password_ctrl, 0, wx.EXPAND)
        self._input_panel.SetSizer(input_sizer)
        root.Add(self._input_panel, 0, wx.ALL | wx.EXPAND, 12)

        self._qr_bitmap = wx.StaticBitmap(panel, bitmap=wx.Bitmap(240, 240))
        self._qr_bitmap.SetName("Telegram Login QR Code")
        self._qr_bitmap.Hide()
        root.Add(self._qr_bitmap, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 12)

        # Action buttons
        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._qr_btn = wx.Button(panel, label="Login via QR")
        self._cancel_qr_btn = wx.Button(panel, label="Use Phone Number")
        self._next_btn = wx.Button(panel, label="Next")
        self._next_btn.SetDefault()
        btn_sizer.Add(self._qr_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(self._cancel_qr_btn, 0, wx.RIGHT, 8)
        btn_sizer.AddStretchSpacer()
        btn_sizer.Add(self._next_btn, 0)
        root.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 12)

        panel.SetSizer(root)
        self.Centre()

        self._next_btn.Bind(wx.EVT_BUTTON, self._on_next)
        self._qr_btn.Bind(wx.EVT_BUTTON, self._on_qr)
        self._cancel_qr_btn.Bind(wx.EVT_BUTTON, self._on_cancel_qr)
        self._input_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_next)
        self._password_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_next)
        self.Bind(wx.EVT_MENU, lambda _e: self.Close(), id=wx.ID_EXIT)
        self.SetAcceleratorTable(wx.AcceleratorTable([(wx.ACCEL_CTRL, ord("Q"), wx.ID_EXIT)]))
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)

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
        if not self or event.stage == AuthStage.READY:
            return
        self._apply_stage(event)

    def _on_auth_error(self, event: AuthErrorEvent) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._status_label.SetLabel(f"Sign-in error. {plain(event.message)}")
        self._next_btn.Enable(True)
        self.Layout()
        self.Fit()
        self._run_async(self._bus.publish(SpeechAnnounceRequested(f"Sign-in error. {plain(event.message)}", True)))

    def _apply_stage(self, event: AuthStateChanged) -> None:
        prev_stage = self._stage
        self._stage = event.stage
        self._next_btn.Enable(True)
        self._status_label.SetLabel("")
        self._creds_panel.Hide()
        self._input_panel.Hide()
        self._country_label.Hide()
        self._country_choice.Hide()
        self._qr_bitmap.Hide()
        self._qr_btn.Hide()
        self._cancel_qr_btn.Hide()

        match event.stage:
            case AuthStage.INITIALIZING:
                self._heading.SetLabel("Loading...")
                self._status_label.SetLabel("Connecting to Telegram, please wait...")
                self._next_btn.Enable(False)

            case AuthStage.NEED_CREDENTIALS:
                self._heading.SetLabel("First Launch — Enter Telegram API Credentials")
                self._status_label.SetLabel("Obtain API ID and Hash from my.telegram.org")
                self._creds_panel.Show()
                self._next_btn.SetLabel("Next")
                self._api_id_ctrl.SetFocus()

            case AuthStage.WAIT_PHONE_NUMBER:
                self._heading.SetLabel("Enter Your Mobile Number")
                self._country_label.Show()
                self._country_choice.Show()
                self._input_label.SetLabel("&Phone Number:")
                self._input_ctrl.SetValue("")
                self._input_ctrl.Show()
                self._password_ctrl.Hide()
                self._input_panel.Show()
                self._qr_btn.Show()
                self._next_btn.SetLabel("Next")
                self._input_ctrl.SetFocus()

            case AuthStage.WAIT_CODE:
                self._heading.SetLabel("Enter Verification Code (OTP)")
                self._input_label.SetLabel("&Verification Code:")
                self._input_ctrl.SetValue("")
                self._input_ctrl.Show()
                self._password_ctrl.Hide()
                self._input_panel.Show()
                self._next_btn.SetLabel("Verify")
                self._input_ctrl.SetFocus()

            case AuthStage.WAIT_PASSWORD:
                self._heading.SetLabel("Two-Step Verification")
                hint = f" (Hint: {event.hint})" if event.hint else ""
                self._input_label.SetLabel(f"2FA &Password{hint}:")
                self._password_ctrl.SetValue("")
                self._input_ctrl.Hide()
                self._password_ctrl.Show()
                self._input_panel.Show()
                self._next_btn.SetLabel("Sign In")
                self._password_ctrl.SetFocus()

            case AuthStage.WAIT_QR_CONFIRMATION:
                self._heading.SetLabel("Scan QR Code with Telegram")
                self._status_label.SetLabel(
                    "Open Telegram on your phone > Settings > Devices > Link Desktop Device."
                )
                if event.qr_link:
                    self._qr_bitmap.SetBitmap(_render_qr_bitmap(event.qr_link))
                self._qr_bitmap.Show()
                self._cancel_qr_btn.Show()
                self._next_btn.Enable(False)
                self._cancel_qr_btn.SetFocus()

        self.Layout()
        self.Fit()
        if prev_stage != event.stage or event.stage != AuthStage.WAIT_QR_CONFIRMATION:
            self._run_async(
                self._bus.publish(SpeechAnnounceRequested(self._heading.GetLabel(), False))
            )

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_ESCAPE and self._stage == AuthStage.WAIT_QR_CONFIRMATION:
            self._on_cancel_qr(event)
            return
        event.Skip()

    def _on_qr(self, _event: wx.Event) -> None:
        self._run_async(self._auth.request_qr_login())

    def _on_cancel_qr(self, _event: wx.Event) -> None:
        self._run_async(self._auth.cancel_qr_login())

    def _format_phone_number(self, raw_number: str) -> str:
        cleaned = raw_number.strip().replace(" ", "").replace("-", "")
        if not cleaned or cleaned.startswith("+"):
            return cleaned
        idx = self._country_choice.GetSelection()
        if 0 <= idx < len(self._countries):
            return f"{self._countries[idx][2]}{cleaned}"
        return cleaned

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
                phone = self._format_phone_number(self._input_ctrl.GetValue())
                self._run_async(self._auth.submit_phone(phone))

            case AuthStage.WAIT_CODE:
                self._run_async(self._auth.submit_code(self._input_ctrl.GetValue()))

            case AuthStage.WAIT_PASSWORD:
                self._run_async(self._auth.submit_password(self._password_ctrl.GetValue()))
