"""Accessible Telegram & App Settings dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.chat_service import ChatService
from nvgram.services.settings_service import SettingsService

_PRIVACY_SETTINGS = [
    ("Last Seen & Online", "userPrivacySettingShowStatus"),
    ("Phone Number", "userPrivacySettingShowPhoneNumber"),
    ("Profile Photos", "userPrivacySettingShowProfilePhoto"),
    ("Calls", "userPrivacySettingAllowCalls"),
    ("Groups & Channels", "userPrivacySettingAllowChatInvites"),
    ("Forwarded Messages", "userPrivacySettingShowLinkInForwardedMessages"),
]

_PRIVACY_RULES = [
    ("Everybody", "userPrivacySettingRuleAllowAll"),
    ("My Contacts", "userPrivacySettingRuleAllowContacts"),
    ("Nobody", "userPrivacySettingRuleRestrictAll"),
]

_SCOPES = [
    ("Private Chats", "notificationSettingsScopePrivateChats"),
    ("Group Chats", "notificationSettingsScopeGroupChats"),
    ("Channels", "notificationSettingsScopeChannelChats"),
]


class SettingsDialog(wx.Dialog):
    """Tabbed Settings: Accessibility, Profile, Privacy, Notifications, Sessions, Storage/Network."""

    def __init__(
        self,
        parent: wx.Window,
        settings: SettingsService,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(parent, title="NVGram Settings", size=(600, 480))
        self._settings = settings
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._sessions: list[dict[str, Any]] = []
        self._proxies: list[dict[str, Any]] = []
        self._blocked: list[dict[str, Any]] = []

        notebook = wx.Notebook(self)

        # Tab 1: Accessibility & Audio
        a11y_panel = wx.Panel(notebook)
        a11y_sizer = wx.BoxSizer(wx.VERTICAL)
        self._speech_cb = wx.CheckBox(a11y_panel, label="Enable screen reader &speech announcements")
        self._earcons_cb = wx.CheckBox(a11y_panel, label="Enable notification &earcon sounds")
        self._incoming_cb = wx.CheckBox(a11y_panel, label="Announce &incoming messages")
        self._typing_cb = wx.CheckBox(a11y_panel, label="Announce &typing status")

        self._speech_cb.SetValue(settings.prefs.speech_enabled)
        self._earcons_cb.SetValue(settings.prefs.earcons_enabled)
        self._incoming_cb.SetValue(settings.prefs.announce_incoming_messages)
        self._typing_cb.SetValue(settings.prefs.announce_typing)

        for cb in (self._speech_cb, self._earcons_cb, self._incoming_cb, self._typing_cb):
            a11y_sizer.Add(cb, 0, wx.ALL, 8)
        a11y_panel.SetSizer(a11y_sizer)
        notebook.AddPage(a11y_panel, "Accessibility")

        # Tab 2: My Profile
        prof_panel = wx.Panel(notebook)
        prof_grid = wx.FlexGridSizer(4, 2, 8, 8)
        prof_grid.AddGrowableCol(1, 1)
        prof_grid.Add(wx.StaticText(prof_panel, label="&First Name:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._fn_ctrl = wx.TextCtrl(prof_panel)
        prof_grid.Add(self._fn_ctrl, 1, wx.EXPAND)
        prof_grid.Add(wx.StaticText(prof_panel, label="&Last Name:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._ln_ctrl = wx.TextCtrl(prof_panel)
        prof_grid.Add(self._ln_ctrl, 1, wx.EXPAND)
        prof_grid.Add(wx.StaticText(prof_panel, label="&Username:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._uname_ctrl = wx.TextCtrl(prof_panel)
        prof_grid.Add(self._uname_ctrl, 1, wx.EXPAND)
        prof_grid.Add(wx.StaticText(prof_panel, label="&Bio:"), 0, wx.ALIGN_TOP)
        self._bio_ctrl = wx.TextCtrl(prof_panel, style=wx.TE_MULTILINE, size=(-1, 70))
        prof_grid.Add(self._bio_ctrl, 1, wx.EXPAND)

        prof_sizer = wx.BoxSizer(wx.VERTICAL)
        prof_sizer.Add(prof_grid, 1, wx.ALL | wx.EXPAND, 10)
        save_prof_btn = wx.Button(prof_panel, label="Update &Profile")
        self._prof_status = wx.StaticText(prof_panel, label="")
        prof_sizer.Add(save_prof_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        prof_sizer.Add(self._prof_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        prof_panel.SetSizer(prof_sizer)
        notebook.AddPage(prof_panel, "My Profile")

        # Tab 3: Privacy & Security
        priv_panel = wx.Panel(notebook)
        priv_sizer = wx.BoxSizer(wx.VERTICAL)
        priv_grid = wx.FlexGridSizer(len(_PRIVACY_SETTINGS), 2, 6, 8)
        priv_grid.AddGrowableCol(1, 1)
        self._priv_choices: dict[str, wx.Choice] = {}
        rule_labels = [r[0] for r in _PRIVACY_RULES]
        for label, key in _PRIVACY_SETTINGS:
            priv_grid.Add(wx.StaticText(priv_panel, label=f"{label}:"), 0, wx.ALIGN_CENTER_VERTICAL)
            ch = wx.Choice(priv_panel, choices=rule_labels)
            ch.SetName(label)
            ch.SetSelection(0)
            self._priv_choices[key] = ch
            priv_grid.Add(ch, 1, wx.EXPAND)
        priv_sizer.Add(priv_grid, 0, wx.ALL | wx.EXPAND, 8)

        priv_btns = wx.BoxSizer(wx.HORIZONTAL)
        apply_priv_btn = wx.Button(priv_panel, label="Apply &Privacy Rules")
        change_2fa_btn = wx.Button(priv_panel, label="Set / Change &2FA Password...")
        priv_btns.Add(apply_priv_btn, 0, wx.RIGHT, 8)
        priv_btns.Add(change_2fa_btn, 0)
        priv_sizer.Add(priv_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        priv_sizer.Add(wx.StaticText(priv_panel, label="Blocked Users:"), 0, wx.LEFT | wx.RIGHT, 8)
        self._blocked_list = wx.ListBox(priv_panel, size=(-1, 70))
        priv_sizer.Add(self._blocked_list, 1, wx.ALL | wx.EXPAND, 8)
        unblock_btn = wx.Button(priv_panel, label="&Unblock Selected")
        priv_sizer.Add(unblock_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        priv_panel.SetSizer(priv_sizer)
        notebook.AddPage(priv_panel, "Privacy")

        # Tab 4: Notifications
        notif_panel = wx.Panel(notebook)
        notif_sizer = wx.BoxSizer(wx.VERTICAL)
        self._scope_mute_cbs: dict[str, wx.CheckBox] = {}
        self._scope_prev_cbs: dict[str, wx.CheckBox] = {}
        for label, scope in _SCOPES:
            box = wx.StaticBoxSizer(wx.HORIZONTAL, notif_panel, label)
            m_cb = wx.CheckBox(notif_panel, label="Mute")
            p_cb = wx.CheckBox(notif_panel, label="Show Preview")
            p_cb.SetValue(True)
            self._scope_mute_cbs[scope] = m_cb
            self._scope_prev_cbs[scope] = p_cb
            box.Add(m_cb, 0, wx.ALL, 6)
            box.Add(p_cb, 0, wx.ALL, 6)
            notif_sizer.Add(box, 0, wx.ALL | wx.EXPAND, 8)
        apply_notif_btn = wx.Button(notif_panel, label="Apply &Notifications")
        notif_sizer.Add(apply_notif_btn, 0, wx.ALL, 8)
        notif_panel.SetSizer(notif_sizer)
        notebook.AddPage(notif_panel, "Notifications")

        # Tab 5: Active Sessions
        sess_panel = wx.Panel(notebook)
        sess_sizer = wx.BoxSizer(wx.VERTICAL)
        self._sess_list = wx.ListBox(sess_panel)
        self._sess_list.SetName("Active Telegram Sessions")
        sess_sizer.Add(self._sess_list, 1, wx.ALL | wx.EXPAND, 8)
        sess_btns = wx.BoxSizer(wx.HORIZONTAL)
        term_btn = wx.Button(sess_panel, label="&Terminate Selected")
        term_all_btn = wx.Button(sess_panel, label="Terminate All &Others")
        sess_btns.Add(term_btn, 0, wx.RIGHT, 8)
        sess_btns.Add(term_all_btn, 0)
        sess_sizer.Add(sess_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        sess_panel.SetSizer(sess_sizer)
        notebook.AddPage(sess_panel, "Sessions")

        # Tab 6: Storage, Proxies & Support
        sys_panel = wx.Panel(notebook)
        sys_sizer = wx.BoxSizer(wx.VERTICAL)
        self._storage_lbl = wx.StaticText(sys_panel, label="Cache size: loading...")
        sys_sizer.Add(self._storage_lbl, 0, wx.ALL, 8)
        top_sys_btns = wx.BoxSizer(wx.HORIZONTAL)
        opt_btn = wx.Button(sys_panel, label="&Optimize Cache")
        support_btn = wx.Button(sys_panel, label="Contact &Telegram Support")
        top_sys_btns.Add(opt_btn, 0, wx.RIGHT, 8)
        top_sys_btns.Add(support_btn, 0)
        sys_sizer.Add(top_sys_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sys_sizer.Add(wx.StaticText(sys_panel, label="Proxies:"), 0, wx.LEFT | wx.RIGHT, 8)
        self._proxy_list = wx.ListBox(sys_panel)
        self._proxy_list.SetName("Proxies")
        sys_sizer.Add(self._proxy_list, 1, wx.ALL | wx.EXPAND, 8)
        p_btns = wx.BoxSizer(wx.HORIZONTAL)
        add_proxy_btn = wx.Button(sys_panel, label="&Add SOCKS5...")
        toggle_proxy_btn = wx.Button(sys_panel, label="Enable / &Disable")
        del_proxy_btn = wx.Button(sys_panel, label="&Remove")
        p_btns.Add(add_proxy_btn, 0, wx.RIGHT, 6)
        p_btns.Add(toggle_proxy_btn, 0, wx.RIGHT, 6)
        p_btns.Add(del_proxy_btn, 0)
        sys_sizer.Add(p_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self._sys_status = wx.StaticText(sys_panel, label="")
        sys_sizer.Add(self._sys_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        sys_panel.SetSizer(sys_sizer)
        notebook.AddPage(sys_panel, "Storage & Network")

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(notebook, 1, wx.ALL | wx.EXPAND, 8)
        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        save_btn = wx.Button(self, wx.ID_OK, "&Save")
        cancel_btn = wx.Button(self, wx.ID_CANCEL, "&Cancel")
        btn_row.AddStretchSpacer()
        btn_row.Add(save_btn, 0, wx.RIGHT, 8)
        btn_row.Add(cancel_btn, 0)
        root.Add(btn_row, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)

        save_btn.Bind(wx.EVT_BUTTON, self._on_save)
        save_prof_btn.Bind(wx.EVT_BUTTON, self._on_save_profile)
        apply_priv_btn.Bind(wx.EVT_BUTTON, self._on_apply_privacy)
        change_2fa_btn.Bind(wx.EVT_BUTTON, self._on_change_2fa)
        unblock_btn.Bind(wx.EVT_BUTTON, self._on_unblock_selected)
        apply_notif_btn.Bind(wx.EVT_BUTTON, self._on_apply_notifications)
        term_btn.Bind(wx.EVT_BUTTON, self._on_term_selected)
        term_all_btn.Bind(wx.EVT_BUTTON, lambda _e: self._run_async(self._settings.terminate_other_sessions()))
        opt_btn.Bind(wx.EVT_BUTTON, lambda _e: self._run_async(self._optimize_storage()))
        support_btn.Bind(wx.EVT_BUTTON, lambda _e: self._run_async(self._open_support()))
        add_proxy_btn.Bind(wx.EVT_BUTTON, self._on_add_proxy)
        toggle_proxy_btn.Bind(wx.EVT_BUTTON, self._on_toggle_proxy)
        del_proxy_btn.Bind(wx.EVT_BUTTON, self._on_remove_proxy)

        self._run_async(self._load_all_remote())

    async def _load_all_remote(self) -> None:
        try:
            me = await self._settings.get_me()
            full = await self._chat_svc.get_user_full_info(int(me["id"]))
            wx.CallAfter(self._apply_profile, me, full)
        except Exception:
            pass
        try:
            sessions = await self._settings.get_active_sessions()
            wx.CallAfter(self._apply_sessions, sessions)
        except Exception:
            pass
        try:
            blocked = await self._settings.get_blocked_users()
            wx.CallAfter(self._apply_blocked, blocked)
        except Exception:
            pass
        try:
            stats = await self._settings.get_storage_statistics()
            proxies = await self._settings.get_proxies()
            wx.CallAfter(self._apply_storage_proxies, stats, proxies)
        except Exception:
            pass
        for _lbl, key in _PRIVACY_SETTINGS:
            try:
                res = await self._settings.get_privacy_rules(key)
                wx.CallAfter(self._apply_privacy_rule, key, res)
            except Exception:
                pass
        for _lbl, scope in _SCOPES:
            try:
                res = await self._settings.get_scope_notifications(scope)
                wx.CallAfter(self._apply_scope_notif, scope, res)
            except Exception:
                pass

    def _apply_profile(self, me: dict[str, Any], full: dict[str, Any]) -> None:
        self._fn_ctrl.SetValue(str(me.get("first_name", "")))
        self._ln_ctrl.SetValue(str(me.get("last_name", "")))
        self._uname_ctrl.SetValue(str(me.get("usernames", {}).get("editable_username", "")))
        self._bio_ctrl.SetValue(str(full.get("bio", {}).get("text", "")))

    def _on_save_profile(self, _e: wx.CommandEvent) -> None:
        fn = self._fn_ctrl.GetValue().strip()
        ln = self._ln_ctrl.GetValue().strip()
        bio = self._bio_ctrl.GetValue().strip()
        uname = self._uname_ctrl.GetValue().strip()
        if fn:
            self._run_async(self._save_profile_async(fn, ln, bio, uname))

    async def _save_profile_async(self, fn: str, ln: str, bio: str, uname: str) -> None:
        await self._settings.update_profile(fn, ln, bio)
        if uname:
            await self._settings.set_username(uname)
        wx.CallAfter(self._prof_status.SetLabel, "Profile updated.")

    def _apply_privacy_rule(self, key: str, res: dict[str, Any]) -> None:
        rules = res.get("rules", [])
        if not rules or key not in self._priv_choices:
            return
        rtype = rules[0].get("@type", "")
        for idx, (_lbl, rname) in enumerate(_PRIVACY_RULES):
            if rname == rtype:
                self._priv_choices[key].SetSelection(idx)
                break

    def _on_apply_privacy(self, _e: wx.CommandEvent) -> None:
        for _lbl, key in _PRIVACY_SETTINGS:
            sel = self._priv_choices[key].GetSelection()
            if 0 <= sel < len(_PRIVACY_RULES):
                rtype = _PRIVACY_RULES[sel][1]
                self._run_async(self._settings.set_privacy_rules(key, [{"@type": rtype}]))

    def _on_change_2fa(self, _e: wx.CommandEvent) -> None:
        old_pw = wx.GetPasswordFromUser("Current 2FA password (leave blank if none):", "2FA", "", self)
        new_pw = wx.GetPasswordFromUser("New 2FA password:", "2FA", "", self)
        if new_pw:
            self._run_async(self._settings.set_2fa_password(old_pw, new_pw))

    def _apply_blocked(self, blocked: list[dict[str, Any]]) -> None:
        self._blocked = blocked
        self._blocked_list.Clear()
        for b in blocked:
            sid = b.get("sender_id", {})
            if sid.get("@type") == "messageSenderUser":
                self._blocked_list.Append(f"User {sid.get('user_id')}")

    def _on_unblock_selected(self, _e: wx.CommandEvent) -> None:
        idx = self._blocked_list.GetSelection()
        if 0 <= idx < len(self._blocked):
            uid = int(self._blocked[idx].get("sender_id", {}).get("user_id", 0))
            if uid:
                self._run_async(self._chat_svc.block_user(uid, block=False))
                self._blocked_list.Delete(idx)

    def _apply_scope_notif(self, scope: str, res: dict[str, Any]) -> None:
        if scope in self._scope_mute_cbs:
            self._scope_mute_cbs[scope].SetValue(int(res.get("mute_for", 0)) > 0)
            self._scope_prev_cbs[scope].SetValue(bool(res.get("show_preview", True)))

    def _on_apply_notifications(self, _e: wx.CommandEvent) -> None:
        for _lbl, scope in _SCOPES:
            mute_for = 2147483647 if self._scope_mute_cbs[scope].GetValue() else 0
            show_prev = self._scope_prev_cbs[scope].GetValue()
            self._run_async(self._settings.set_scope_notifications(scope, mute_for, show_prev))

    def _apply_sessions(self, sessions: list[dict[str, Any]]) -> None:
        self._sessions = sessions
        self._sess_list.Clear()
        for s in sessions:
            label = f"{s.get('device_model', 'Device')} ({s.get('application_name', '')}) — {s.get('country', '')}"
            if s.get("is_current"):
                label += " [Current]"
            self._sess_list.Append(label)

    def _on_term_selected(self, _event: wx.CommandEvent) -> None:
        idx = self._sess_list.GetSelection()
        if 0 <= idx < len(self._sessions):
            sid = int(self._sessions[idx]["id"])
            self._run_async(self._settings.terminate_session(sid))

    def _apply_storage_proxies(self, stats: dict[str, Any], proxies: list[dict[str, Any]]) -> None:
        total_mb = int(stats.get("size", 0)) / (1024 * 1024)
        self._storage_lbl.SetLabel(f"Total cached media: {total_mb:.1f} MB")
        self._proxies = proxies
        self._proxy_list.Clear()
        for p in proxies:
            status = "Enabled" if p.get("is_enabled") else "Disabled"
            self._proxy_list.Append(f"{p.get('server')}:{p.get('port')} [{status}]")

    def _on_add_proxy(self, _e: wx.CommandEvent) -> None:
        server = wx.GetTextFromUser("SOCKS5 Server:", "Add Proxy", "", self)
        if not server:
            return
        port_str = wx.GetTextFromUser("Port:", "Add Proxy", "1080", self)
        if port_str.isdigit():
            self._run_async(self._add_proxy_async(server.strip(), int(port_str)))

    async def _add_proxy_async(self, server: str, port: int) -> None:
        await self._settings.add_socks5_proxy(server, port)
        proxies = await self._settings.get_proxies()
        wx.CallAfter(self._apply_storage_proxies, {}, proxies)

    def _on_toggle_proxy(self, _e: wx.CommandEvent) -> None:
        idx = self._proxy_list.GetSelection()
        if 0 <= idx < len(self._proxies):
            p = self._proxies[idx]
            self._run_async(
                self._settings.toggle_proxy(int(p["id"]), not bool(p.get("is_enabled")))
            )

    def _on_remove_proxy(self, _e: wx.CommandEvent) -> None:
        idx = self._proxy_list.GetSelection()
        if 0 <= idx < len(self._proxies):
            pid = int(self._proxies[idx]["id"])
            self._run_async(self._settings.remove_proxy(pid))
            self._proxy_list.Delete(idx)

    async def _optimize_storage(self) -> None:
        await self._settings.optimize_storage()
        wx.CallAfter(self._sys_status.SetLabel, "Local cache optimized.")

    async def _open_support(self) -> None:
        user = await self._chat_svc.get_support_user()
        wx.CallAfter(
            self._sys_status.SetLabel,
            f"Telegram Support user ID: {user.get('id', 'Unknown')}",
        )

    def _on_save(self, _event: wx.CommandEvent) -> None:
        self._settings.prefs.speech_enabled = self._speech_cb.GetValue()
        self._settings.prefs.earcons_enabled = self._earcons_cb.GetValue()
        self._settings.prefs.announce_incoming_messages = self._incoming_cb.GetValue()
        self._settings.prefs.announce_typing = self._typing_cb.GetValue()
        self._settings.save_prefs()
        self.EndModal(wx.ID_OK)
