"""Accessible Unigram-style Pinned Messages & tabbed Group/Channel Management dialogs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import wx

from nvgram.core.user_message import plain
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService
from nvgram.ui.menu_utils import popup_menu_at
from nvgram.ui.message_formatting import format_message_preview

_SLOW_MODE_OPTIONS: tuple[tuple[str, int], ...] = (
    ("Off", 0),
    ("10 seconds", 10),
    ("30 seconds", 30),
    ("1 minute", 60),
    ("5 minutes", 300),
    ("15 minutes", 900),
    ("1 hour", 3600),
)

_AUTO_DELETE_OPTIONS: tuple[tuple[str, int], ...] = (
    ("Off", 0),
    ("1 day", 86400),
    ("1 week", 604800),
    ("1 month", 2592000),
)

_PERMISSION_FIELDS: tuple[tuple[str, str], ...] = (
    ("Send messages", "can_send_basic_messages"),
    ("Send photos", "can_send_photos"),
    ("Send videos", "can_send_videos"),
    ("Send music / audio", "can_send_audios"),
    ("Send files / documents", "can_send_documents"),
    ("Send voice messages", "can_send_voice_notes"),
    ("Send video messages", "can_send_video_notes"),
    ("Send polls", "can_send_polls"),
    ("Send stickers and GIFs", "can_send_other_messages"),
    ("Embed link previews", "can_add_link_previews"),
    ("Pin messages", "can_pin_messages"),
    ("Create topics", "can_create_topics"),
    ("Invite users", "can_invite_users"),
    ("Change group info", "can_change_info"),
)


def _copy_to_clipboard(text: str) -> bool:
    if not text:
        return False
    if wx.TheClipboard.Open():
        try:
            wx.TheClipboard.SetData(wx.TextDataObject(text))
            return True
        finally:
            wx.TheClipboard.Close()
    return False


class PinnedMessagesDialog(wx.Dialog):
    """View ALL pinned messages in a chat, jump to any, unpin selected, or unpin all."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_jump: Callable[[int], None] | None = None,
        client: ClientService | None = None,
    ) -> None:
        super().__init__(parent, title="Pinned Messages", size=(560, 420))
        self._chat_id = chat_id
        self._chat_svc = chat_svc
        self._client = client
        self._run_async = run_async
        self._on_jump = on_jump
        self._messages: list[dict[str, Any]] = []

        root = wx.BoxSizer(wx.VERTICAL)
        self._status_lbl = wx.StaticText(self, label="Loading pinned messages...")
        root.Add(self._status_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 10)

        self._list = wx.ListBox(self, style=wx.LB_SINGLE)
        self._list.SetName("Pinned Messages")
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self._jump_btn = wx.Button(self, label="&Jump to Message")
        self._unpin_btn = wx.Button(self, label="&Unpin")
        self._unpin_all_btn = wx.Button(self, label="Unpin &All")
        self._refresh_btn = wx.Button(self, label="&Refresh")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        for btn in (self._jump_btn, self._unpin_btn, self._unpin_all_btn, self._refresh_btn):
            row.Add(btn, 0, wx.RIGHT, 6)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._jump_selected())
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
        self._jump_btn.Bind(wx.EVT_BUTTON, lambda _e: self._jump_selected())
        self._unpin_btn.Bind(wx.EVT_BUTTON, self._on_unpin)
        self._unpin_all_btn.Bind(wx.EVT_BUTTON, self._on_unpin_all)
        self._refresh_btn.Bind(wx.EVT_BUTTON, lambda _e: self._run_async(self._load()))
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)

        self._run_async(self._load())

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self.EndModal(wx.ID_CANCEL)
            return
        event.Skip()

    def _on_list_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._jump_selected()
            return
        if code == wx.WXK_DELETE:
            self._on_unpin(None)
            return
        event.Skip()

    def _sender_label(self, msg: dict[str, Any]) -> str:
        sid = msg.get("sender_id") or {}
        if sid.get("@type") == "messageSenderUser" and self._client is not None:
            uid = int(sid.get("user_id", 0))
            u = getattr(self._client, "users", {}).get(uid, {})
            first = str(u.get("first_name", "") or "").strip()
            last = str(u.get("last_name", "") or "").strip()
            name = " ".join(p for p in (first, last) if p).strip()
            if name:
                return name
        if sid.get("@type") == "messageSenderChat" and self._client is not None:
            cid = int(sid.get("chat_id", 0))
            c = getattr(self._client, "chats", {}).get(cid, {})
            if c.get("title"):
                return str(c["title"])
        return ""

    def _format_row(self, msg: dict[str, Any]) -> str:
        preview = format_message_preview(msg, max_len=100) or "Message"
        sender = self._sender_label(msg)
        ts = int(msg.get("date", 0) or 0)
        date_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts > 0 else ""
        parts = [p for p in (sender, preview, date_str) if p]
        return " — ".join(parts)

    async def _load(self) -> None:
        try:
            fetch_all = getattr(self._chat_svc, "get_all_pinned_messages", None)
            if callable(fetch_all):
                msgs = await fetch_all(self._chat_id)
            else:
                msgs = await self._chat_svc.get_pinned_messages(self._chat_id, limit=100)
            wx.CallAfter(self._apply, list(msgs))
        except Exception as exc:
            wx.CallAfter(self._set_status, f"Failed to load pinned messages: {plain(exc)}")

    def _set_status(self, text: str) -> None:
        if self and not self.IsBeingDeleted():
            self._status_lbl.SetLabel(text)

    def _apply(self, msgs: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._messages = msgs
        count = len(msgs)
        self.SetTitle(f"Pinned Messages ({count})" if count else "Pinned Messages")
        self._status_lbl.SetLabel(
            f"{count} pinned message{'s' if count != 1 else ''}."
            if count
            else "No pinned messages in this chat."
        )
        self._list.Clear()
        for m in msgs:
            self._list.Append(self._format_row(m))
        has_items = count > 0
        self._jump_btn.Enable(has_items and self._on_jump is not None)
        self._unpin_btn.Enable(has_items)
        self._unpin_all_btn.Enable(has_items)
        if has_items:
            self._list.SetSelection(0)
            self._list.SetFocus()

    def _jump_selected(self) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages) and self._on_jump is not None:
            mid = int(self._messages[idx]["id"])
            self.EndModal(wx.ID_OK)
            self._on_jump(mid)

    def _on_unpin(self, _event: wx.CommandEvent | None) -> None:
        idx = self._list.GetSelection()
        if 0 <= idx < len(self._messages):
            mid = int(self._messages[idx]["id"])
            self._run_async(self._unpin_and_reload(mid))

    async def _unpin_and_reload(self, mid: int) -> None:
        try:
            await self._chat_svc.unpin_message(self._chat_id, mid)
        except Exception as exc:
            wx.CallAfter(self._set_status, f"Unpin failed: {plain(exc)}")
            return
        await self._load()

    def _on_unpin_all(self, _event: wx.CommandEvent) -> None:
        if not self._messages:
            return
        if (
            wx.MessageBox(
                f"Unpin all {len(self._messages)} pinned messages?",
                "Unpin All",
                wx.YES_NO | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._unpin_all_and_reload())

    async def _unpin_all_and_reload(self) -> None:
        try:
            await self._chat_svc.unpin_all_messages(self._chat_id)
        except Exception as exc:
            wx.CallAfter(self._set_status, f"Unpin all failed: {plain(exc)}")
            return
        await self._load()


class CreateInviteLinkDialog(wx.Dialog):
    """Accessible dialog to create a custom Telegram invite link."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, title="Create Invite Link", size=(420, -1))
        root = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(2, 2, 8, 8)
        grid.AddGrowableCol(1, 1)

        grid.Add(wx.StaticText(self, label="Link &Name (optional):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._name_ctrl = wx.TextCtrl(self)
        self._name_ctrl.SetName("Invite link name")
        self._name_ctrl.SetHint("e.g., Team Members")
        grid.Add(self._name_ctrl, 1, wx.EXPAND)

        grid.Add(wx.StaticText(self, label="&Member Limit (0 = unlimited):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._limit_ctrl = wx.SpinCtrl(self, min=0, max=99999, initial=0)
        self._limit_ctrl.SetName("Member limit")
        grid.Add(self._limit_ctrl, 1, wx.EXPAND)

        root.Add(grid, 0, wx.ALL | wx.EXPAND, 12)
        self._approval_cb = wx.CheckBox(self, label="Require &admin approval to join")
        root.Add(self._approval_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        btns = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns is not None:
            root.Add(btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
        self.SetSizerAndFit(root)
        self.CentreOnParent()
        self._name_ctrl.SetFocus()

    def get_values(self) -> tuple[str, int, bool]:
        return (
            self._name_ctrl.GetValue().strip(),
            int(self._limit_ctrl.GetValue()),
            bool(self._approval_cb.GetValue()),
        )


class GroupManageDialog(wx.Dialog):
    """Full Unigram-style tabbed Group/Channel Editor: Info, Invite Links, Permissions, Actions."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        client: ClientService,
        chat_svc: ChatService,
        run_async: Callable[[Any], None],
        on_left_chat: Callable[[], None] | None = None,
        on_updated: Callable[[], None] | None = None,
    ) -> None:
        chat = client.chats.get(chat_id, {})
        title = str(chat.get("title", "Chat"))
        super().__init__(parent, title=f"Edit — {title}", size=(620, 520))
        self._chat_id = chat_id
        self._client = client
        self._chat_svc = chat_svc
        self._run_async = run_async
        self._on_left_chat = on_left_chat
        self._on_updated = on_updated

        ctype = chat.get("type") or {}
        self._ctype_name = str(ctype.get("@type", ""))
        self._supergroup_id = (
            int(ctype.get("supergroup_id", 0)) if self._ctype_name == "chatTypeSupergroup" else 0
        )
        self._basic_group_id = (
            int(ctype.get("basic_group_id", 0)) if self._ctype_name == "chatTypeBasicGroup" else 0
        )
        sg = (
            getattr(client, "supergroups", {}).get(self._supergroup_id, {})
            if self._supergroup_id
            else {}
        )
        self._is_channel = bool(sg.get("is_channel", False))
        self._invite_links: list[dict[str, Any]] = []
        self._primary_invite_link: str = ""
        self._show_revoked_links: bool = False
        self._is_owner, self._can_change_info, self._can_invite_users, self._can_restrict_members = (
            self._my_rights(chat, sg)
        )
        self._initial_title: str = title.strip()
        self._initial_desc: str = ""
        self._initial_username: str = ""
        self._initial_is_forum: bool = bool(sg.get("is_forum", False))
        self._initial_slow_mode: int = 0
        self._initial_auto_delete: int = int(chat.get("message_auto_delete_time", 0) or 0)
        self._initial_history_available: bool = True

        notebook = wx.Notebook(self)
        self._notebook = notebook

        # --- Tab 1: Info & Settings ---
        info_panel = wx.Panel(notebook)
        info_sizer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(0, 2, 8, 8)
        grid.AddGrowableCol(1, 1)

        noun = "Channel" if self._is_channel else "Group"
        grid.Add(wx.StaticText(info_panel, label="&Title:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._title = wx.TextCtrl(info_panel, value=title)
        self._title.SetName(f"{noun} title")
        grid.Add(self._title, 1, wx.EXPAND)

        grid.Add(wx.StaticText(info_panel, label="&Description:"), 0, wx.ALIGN_TOP)
        self._desc = wx.TextCtrl(info_panel, style=wx.TE_MULTILINE, size=(-1, 80))
        self._desc.SetName(f"{noun} description")
        grid.Add(self._desc, 1, wx.EXPAND)

        self._username_ctrl: wx.TextCtrl | None = None
        if self._supergroup_id:
            usernames = sg.get("usernames") or {}
            self._initial_username = str(
                usernames.get("editable_username")
                or ((usernames.get("active_usernames") or [""])[0])
            )
            grid.Add(wx.StaticText(info_panel, label="Public &Username:"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._username_ctrl = wx.TextCtrl(info_panel, value=self._initial_username)
            self._username_ctrl.SetName("Public username")
            self._username_ctrl.SetHint("Leave blank for private group/channel")
            grid.Add(self._username_ctrl, 1, wx.EXPAND)

        grid.Add(wx.StaticText(info_panel, label="&Auto-Delete Messages:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._auto_delete_choice = wx.Choice(
            info_panel, choices=[lbl for lbl, _sec in _AUTO_DELETE_OPTIONS]
        )
        self._auto_delete_choice.SetName("Auto-delete messages timer")
        self._select_choice_by_value(
            self._auto_delete_choice, _AUTO_DELETE_OPTIONS, self._initial_auto_delete
        )
        grid.Add(self._auto_delete_choice, 1, wx.EXPAND)

        self._slow_mode_choice: wx.Choice | None = None
        self._history_choice: wx.Choice | None = None
        self._forum_cb: wx.CheckBox | None = None
        if self._supergroup_id and not self._is_channel:
            grid.Add(
                wx.StaticText(info_panel, label="Chat &History for New Members:"),
                0,
                wx.ALIGN_CENTER_VERTICAL,
            )
            self._history_choice = wx.Choice(info_panel, choices=["Visible", "Hidden"])
            self._history_choice.SetName("Chat history for new members")
            self._history_choice.SetSelection(0)
            grid.Add(self._history_choice, 1, wx.EXPAND)

        info_sizer.Add(grid, 0, wx.ALL | wx.EXPAND, 12)

        if self._supergroup_id and not self._is_channel:
            self._forum_cb = wx.CheckBox(info_panel, label="Enable &Forum Topics")
            self._forum_cb.SetValue(self._initial_is_forum)
            info_sizer.Add(self._forum_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        save_row = wx.BoxSizer(wx.HORIZONTAL)
        save_btn = wx.Button(info_panel, label="&Save Info")
        save_btn.Enable(self._can_change_info)
        save_row.Add(save_btn, 0, wx.RIGHT, 8)
        self._info_status = wx.StaticText(info_panel, label="Loading current group info...")
        save_row.Add(self._info_status, 1, wx.ALIGN_CENTER_VERTICAL)
        info_sizer.Add(save_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
        if not self._can_change_info:
            self._title.Disable()
            self._desc.Disable()
            if self._username_ctrl is not None:
                self._username_ctrl.Disable()
            self._auto_delete_choice.Disable()
            if self._slow_mode_choice is not None:
                self._slow_mode_choice.Disable()
            if self._history_choice is not None:
                self._history_choice.Disable()
            if self._forum_cb is not None:
                self._forum_cb.Disable()
        info_panel.SetSizer(info_sizer)
        notebook.AddPage(info_panel, "Info")

        # --- Tab 2: Invite Links ---
        links_panel = wx.Panel(notebook)
        links_sizer = wx.BoxSizer(wx.VERTICAL)
        links_sizer.Add(
            wx.StaticText(links_panel, label="Primary Invite Link:"),
            0,
            wx.LEFT | wx.RIGHT | wx.TOP,
            10,
        )
        primary_row = wx.BoxSizer(wx.HORIZONTAL)
        self._primary_link_lbl = wx.StaticText(links_panel, label="None")
        self._primary_link_lbl.SetName("Primary invite link")
        self._copy_primary_btn = wx.Button(links_panel, label="Copy &Primary")
        self._copy_primary_btn.SetName("Copy primary invite link")
        self._copy_primary_btn.Disable()
        self._reset_primary_btn = wx.Button(links_panel, label="Rese&t Primary")
        self._reset_primary_btn.SetName("Reset primary invite link")
        primary_row.Add(self._primary_link_lbl, 1, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 6)
        primary_row.Add(self._copy_primary_btn, 0, wx.RIGHT, 6)
        primary_row.Add(self._reset_primary_btn, 0)
        links_sizer.Add(primary_row, 0, wx.ALL | wx.EXPAND, 10)

        links_sizer.Add(
            wx.StaticText(links_panel, label="Additional Invite Links:"),
            0,
            wx.LEFT | wx.RIGHT,
            10,
        )
        self._links_list = wx.ListBox(links_panel, style=wx.LB_SINGLE)
        self._links_list.SetName("Additional invite links")
        links_sizer.Add(self._links_list, 1, wx.ALL | wx.EXPAND, 10)

        self._revoked_cb = wx.CheckBox(links_panel, label="Show re&voked links")
        links_sizer.Add(self._revoked_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        links_btns = wx.BoxSizer(wx.HORIZONTAL)
        create_link_btn = wx.Button(links_panel, label="Create &New Link...")
        self._copy_link_btn = wx.Button(links_panel, label="&Copy Selected")
        self._copy_link_btn.Disable()
        copy_link_btn = self._copy_link_btn
        revoke_link_btn = wx.Button(links_panel, label="&Revoke Selected")
        refresh_links_btn = wx.Button(links_panel, label="Re&fresh")
        for btn in (create_link_btn, copy_link_btn, revoke_link_btn, refresh_links_btn):
            links_btns.Add(btn, 0, wx.RIGHT, 6)
        create_link_btn.Enable(self._can_invite_users)
        revoke_link_btn.Enable(self._can_invite_users)
        refresh_links_btn.Enable(self._can_invite_users)
        self._reset_primary_btn.Enable(self._can_invite_users)
        links_sizer.Add(links_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        self._links_status = wx.StaticText(links_panel, label="")
        links_sizer.Add(self._links_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        links_panel.SetSizer(links_sizer)
        notebook.AddPage(links_panel, "Invite Links")

        # --- Tab 3: Permissions (groups & supergroups) ---
        self._perm_cbs: dict[str, wx.CheckBox] = {}
        self._perm_status: wx.StaticText | None = None
        if not self._is_channel:
            perm_panel = wx.Panel(notebook)
            perm_sizer = wx.BoxSizer(wx.VERTICAL)
            perm_grid = wx.GridSizer(0, 2, 6, 12)
            perms = chat.get("permissions") or {}
            default_perms = {
                "can_send_basic_messages": True,
                "can_send_photos": True,
                "can_send_videos": True,
                "can_send_audios": True,
                "can_send_documents": True,
                "can_send_voice_notes": True,
                "can_send_video_notes": True,
                "can_send_polls": True,
                "can_send_other_messages": True,
                "can_add_link_previews": True,
                "can_change_info": False,
                "can_invite_users": True,
                "can_pin_messages": False,
                "can_create_topics": False,
            }
            for label, key in _PERMISSION_FIELDS:
                cb = wx.CheckBox(perm_panel, label=label)
                cb.SetValue(bool(perms.get(key, default_perms.get(key, False))))
                self._perm_cbs[key] = cb
                perm_grid.Add(cb, 0, wx.EXPAND)
            perm_sizer.Add(perm_grid, 1, wx.ALL | wx.EXPAND, 12)
            if self._supergroup_id:
                slow_row = wx.BoxSizer(wx.HORIZONTAL)
                slow_row.Add(
                    wx.StaticText(perm_panel, label="&Slow Mode:"),
                    0,
                    wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
                    8,
                )
                self._slow_mode_choice = wx.Choice(
                    perm_panel, choices=[lbl for lbl, _sec in _SLOW_MODE_OPTIONS]
                )
                self._slow_mode_choice.SetName("Slow mode delay")
                self._slow_mode_choice.SetSelection(0)
                if not self._can_restrict_members:
                    self._slow_mode_choice.Disable()
                slow_row.Add(self._slow_mode_choice, 1, wx.EXPAND)
                perm_sizer.Add(slow_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
            perm_btn_row = wx.BoxSizer(wx.HORIZONTAL)
            apply_perm_btn = wx.Button(perm_panel, label="&Apply Permissions")
            apply_perm_btn.Bind(wx.EVT_BUTTON, self._on_apply_permissions)
            if not self._can_restrict_members:
                apply_perm_btn.Disable()
                for cb in self._perm_cbs.values():
                    cb.Disable()
            self._perm_status = wx.StaticText(perm_panel, label="")
            perm_btn_row.Add(apply_perm_btn, 0, wx.RIGHT, 8)
            perm_btn_row.Add(self._perm_status, 1, wx.ALIGN_CENTER_VERTICAL)
            perm_sizer.Add(perm_btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
            perm_panel.SetSizer(perm_sizer)
            notebook.AddPage(perm_panel, "Permissions")

        # --- Tab 4: Actions ---
        actions_panel = wx.Panel(notebook)
        act_sizer = wx.BoxSizer(wx.VERTICAL)
        add_member_btn = wx.Button(actions_panel, label="Add &Member from Contacts...")
        unpin_all_btn = wx.Button(actions_panel, label="&Unpin All Messages")
        copy_id_btn = wx.Button(actions_panel, label="Copy Chat &ID")
        clear_btn = wx.Button(actions_panel, label="&Clear Chat History")
        leave_btn = wx.Button(
            actions_panel, label="&Leave Channel" if self._is_channel else "&Leave Group"
        )
        for btn in (add_member_btn, unpin_all_btn, copy_id_btn, clear_btn, leave_btn):
            act_sizer.Add(btn, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 10)
        self._actions_status = wx.StaticText(actions_panel, label="")
        act_sizer.Add(self._actions_status, 0, wx.ALL | wx.EXPAND, 10)
        actions_panel.SetSizer(act_sizer)
        notebook.AddPage(actions_panel, "Actions")

        # --- Root ---
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(notebook, 1, wx.ALL | wx.EXPAND, 8)
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        root.Add(close_btn, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
        self.SetSizer(root)

        # Bindings
        save_btn.Bind(wx.EVT_BUTTON, self._on_save)
        self._copy_primary_btn.Bind(wx.EVT_BUTTON, self._on_copy_primary_link)
        self._reset_primary_btn.Bind(wx.EVT_BUTTON, self._on_reset_primary_link)
        create_link_btn.Bind(wx.EVT_BUTTON, self._on_create_invite_link)
        copy_link_btn.Bind(wx.EVT_BUTTON, self._on_copy_selected_link)
        revoke_link_btn.Bind(wx.EVT_BUTTON, self._on_revoke_selected_link)
        refresh_links_btn.Bind(wx.EVT_BUTTON, lambda _e: self._run_async(self._load_invite_links()))
        self._revoked_cb.Bind(wx.EVT_CHECKBOX, self._on_toggle_revoked_links)
        self._links_list.Bind(wx.EVT_KEY_DOWN, self._on_links_key)
        self._links_list.Bind(wx.EVT_CONTEXT_MENU, self._on_links_context_menu)
        self._links_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_copy_selected_link)
        add_member_btn.Bind(wx.EVT_BUTTON, self._on_add_member)
        unpin_all_btn.Bind(wx.EVT_BUTTON, self._on_unpin_all)
        copy_id_btn.Bind(wx.EVT_BUTTON, self._on_copy_chat_id)
        clear_btn.Bind(wx.EVT_BUTTON, self._on_clear)
        leave_btn.Bind(wx.EVT_BUTTON, self._on_leave)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)

        self._run_async(self._load_current_info())
        if self._can_invite_users:
            self._run_async(self._load_invite_links())
        else:
            self._set_links_status("Admin invite permission required to manage invite links.")

    def _my_rights(
        self, chat: dict[str, Any], sg: dict[str, Any]
    ) -> tuple[bool, bool, bool, bool]:
        """Return (is_owner, can_change_info, can_invite_users, can_restrict_members)."""
        st: dict[str, Any] = {}
        if self._supergroup_id:
            st = sg.get("status") or {}
        elif self._basic_group_id:
            bg = getattr(self._client, "basic_groups", {}).get(self._basic_group_id, {}) or {}
            st = bg.get("status") or {}
        stype = str(st.get("@type", ""))
        if stype == "chatMemberStatusCreator":
            return True, True, True, True
        if stype == "chatMemberStatusAdministrator":
            rights = st.get("rights") or {}
            return (
                False,
                bool(rights.get("can_change_info", False)),
                bool(rights.get("can_invite_users", False)),
                bool(rights.get("can_restrict_members", False)),
            )
        return False, False, False, False

    def _on_toggle_revoked_links(self, _event: wx.CommandEvent) -> None:
        self._show_revoked_links = bool(self._revoked_cb.GetValue())
        if self._can_invite_users:
            self._run_async(self._load_invite_links())

    def _on_links_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_copy_selected_link(event)
            return
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_links_context_menu, None)
            return
        event.Skip()

    def _on_links_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        if not self or self.IsBeingDeleted():
            return
        idx = self._links_list.GetSelection()
        if not (0 <= idx < len(self._invite_links)):
            return
        menu = wx.Menu()
        m_copy = menu.Append(wx.ID_ANY, "&Copy Invite Link")
        menu.Bind(wx.EVT_MENU, self._on_copy_selected_link, m_copy)
        if self._can_invite_users:
            m_rev = menu.Append(wx.ID_ANY, "&Revoke Invite Link")
            menu.Bind(wx.EVT_MENU, self._on_revoke_selected_link, m_rev)
        popup_menu_at(self._links_list, menu)

    @staticmethod
    def _select_choice_by_value(
        choice: wx.Choice, options: tuple[tuple[str, int], ...], value: int
    ) -> None:
        for idx, (_lbl, val) in enumerate(options):
            if val == value:
                choice.SetSelection(idx)
                return
        choice.SetSelection(0)

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self.EndModal(wx.ID_CANCEL)
            return
        event.Skip()

    async def _load_current_info(self) -> None:
        full: dict[str, Any] = {}
        try:
            if self._supergroup_id:
                full = await self._chat_svc.get_supergroup_full_info(self._supergroup_id)
            elif self._basic_group_id:
                full = await self._chat_svc.get_basic_group_full_info(self._basic_group_id)
        except Exception as exc:
            wx.CallAfter(self._set_info_status, f"Could not load details: {plain(exc)}")
            return
        wx.CallAfter(self._apply_loaded_info, full)

    def _apply_loaded_info(self, full: dict[str, Any]) -> None:
        if not self or self.IsBeingDeleted():
            return
        desc = str(full.get("description", "") or "")
        self._initial_desc = desc.strip()
        self._desc.SetValue(desc)
        invite = str((full.get("invite_link") or {}).get("invite_link", "") or "")
        if invite:
            self._primary_invite_link = invite
            self._primary_link_lbl.SetLabel(invite)
            self._copy_primary_btn.Enable(True)
        if self._slow_mode_choice is not None:
            self._initial_slow_mode = int(full.get("slow_mode_delay", 0) or 0)
            self._select_choice_by_value(
                self._slow_mode_choice, _SLOW_MODE_OPTIONS, self._initial_slow_mode
            )
        if self._history_choice is not None and "is_all_history_available" in full:
            self._initial_history_available = bool(full.get("is_all_history_available", True))
            self._history_choice.SetSelection(0 if self._initial_history_available else 1)
        self._set_info_status("Ready.")

    def _set_info_status(self, text: str) -> None:
        if self and not self.IsBeingDeleted():
            self._info_status.SetLabel(text)

    def _on_save(self, _event: wx.CommandEvent) -> None:
        title = self._title.GetValue().strip()
        desc = self._desc.GetValue().strip()
        username = self._username_ctrl.GetValue().strip().lstrip("@") if self._username_ctrl else None
        auto_delete = _AUTO_DELETE_OPTIONS[max(0, self._auto_delete_choice.GetSelection())][1]
        slow_mode = (
            _SLOW_MODE_OPTIONS[max(0, self._slow_mode_choice.GetSelection())][1]
            if self._slow_mode_choice is not None
            else None
        )
        history_available = (
            self._history_choice.GetSelection() == 0
            if self._history_choice is not None
            else None
        )
        is_forum = self._forum_cb.GetValue() if self._forum_cb is not None else None
        self._set_info_status("Saving...")
        self._run_async(
            self._save_async(
                title, desc, username, auto_delete, slow_mode, history_available, is_forum
            )
        )

    async def _save_async(
        self,
        title: str,
        desc: str,
        username: str | None,
        auto_delete: int,
        slow_mode: int | None,
        history_available: bool | None,
        is_forum: bool | None,
    ) -> None:
        errors: list[str] = []
        if title and title != self._initial_title:
            try:
                await self._chat_svc.set_chat_title(self._chat_id, title)
                self._initial_title = title
            except Exception as exc:
                errors.append(f"Title: {plain(exc)}")
        if desc != self._initial_desc:
            try:
                await self._chat_svc.set_chat_description(self._chat_id, desc)
                self._initial_desc = desc
            except Exception as exc:
                errors.append(f"Description: {plain(exc)}")
        if username is not None and username != self._initial_username and self._supergroup_id:
            try:
                await self._chat_svc.set_supergroup_username(self._supergroup_id, username)
                self._initial_username = username
            except Exception as exc:
                errors.append(f"Username: {plain(exc)}")
        if auto_delete != self._initial_auto_delete:
            try:
                await self._chat_svc.set_chat_auto_delete_time(self._chat_id, auto_delete)
                self._initial_auto_delete = auto_delete
            except Exception as exc:
                errors.append(f"Auto-delete: {plain(exc)}")
        if slow_mode is not None and slow_mode != self._initial_slow_mode:
            try:
                await self._chat_svc.set_chat_slow_mode_delay(self._chat_id, slow_mode)
                self._initial_slow_mode = slow_mode
            except Exception as exc:
                errors.append(f"Slow mode: {plain(exc)}")
        if (
            history_available is not None
            and history_available != self._initial_history_available
            and self._supergroup_id
        ):
            try:
                await self._chat_svc.toggle_supergroup_history_available(
                    self._supergroup_id, history_available
                )
                self._initial_history_available = history_available
            except Exception as exc:
                errors.append(f"History: {plain(exc)}")
        if is_forum is not None and is_forum != self._initial_is_forum and self._supergroup_id:
            try:
                await self._chat_svc.toggle_supergroup_is_forum(self._supergroup_id, is_forum)
                self._initial_is_forum = is_forum
            except Exception as exc:
                errors.append(f"Topics: {plain(exc)}")

        def _finish() -> None:
            if not self or self.IsBeingDeleted():
                return
            if errors:
                self._info_status.SetLabel("Saved with errors: " + "; ".join(errors))
            else:
                self._info_status.SetLabel("Group info saved.")
            if self._on_updated is not None:
                self._on_updated()

        wx.CallAfter(_finish)

    # --- Invite Links ---

    async def _load_invite_links(self) -> None:
        if not self._can_invite_users:
            return
        fetch = getattr(self._chat_svc, "get_chat_invite_links", None)
        if not callable(fetch):
            return
        try:
            links = await fetch(self._chat_id, is_revoked=self._show_revoked_links, limit=50)
            wx.CallAfter(self._apply_invite_links, list(links))
        except Exception as exc:
            wx.CallAfter(self._set_links_status, f"Could not load invite links: {plain(exc)}")

    def _set_links_status(self, text: str) -> None:
        if self and not self.IsBeingDeleted():
            self._links_status.SetLabel(text)

    def _apply_invite_links(self, links: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._invite_links = []
        self._links_list.Clear()
        for lnk in links:
            url = str(lnk.get("invite_link", "") or "")
            if lnk.get("is_primary") and url:
                self._primary_invite_link = url
                self._primary_link_lbl.SetLabel(url)
                self._copy_primary_btn.Enable(True)
                continue
            self._invite_links.append(lnk)
            name = str(lnk.get("name", "") or "").strip()
            used = int(lnk.get("member_count", 0) or 0)
            limit = int(lnk.get("member_limit", 0) or 0)
            usage = f"{used}/{limit}" if limit else f"{used} joined"
            tag = " [Approval]" if lnk.get("creates_join_request") else ""
            label = f"{name + ': ' if name else ''}{url} ({usage}){tag}"
            self._links_list.Append(label)
        if self._invite_links:
            self._links_list.SetSelection(0)
        self._copy_link_btn.Enable(bool(self._invite_links))
        self._links_status.SetLabel(f"{len(self._invite_links)} additional link(s).")

    def _on_copy_primary_link(self, _event: wx.CommandEvent) -> None:
        if _copy_to_clipboard(self._primary_invite_link):
            self._set_links_status("Primary invite link copied.")

    def _on_reset_primary_link(self, _event: wx.CommandEvent) -> None:
        if (
            wx.MessageBox(
                "Reset primary invite link? The old primary link will stop working.",
                "Reset Primary Link",
                wx.YES_NO | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._reset_primary_async())

    async def _reset_primary_async(self) -> None:
        try:
            res = await self._chat_svc.replace_primary_invite_link(self._chat_id)
            new_url = str((res or {}).get("invite_link", "") or "")

            def _apply() -> None:
                if not self:
                    return
                if new_url:
                    self._primary_invite_link = new_url
                    self._primary_link_lbl.SetLabel(new_url)
                    self._copy_primary_btn.Enable(True)
                self._links_status.SetLabel("Primary invite link reset.")
                if self._on_updated is not None:
                    self._on_updated()

            wx.CallAfter(_apply)
        except Exception as exc:
            wx.CallAfter(self._set_links_status, f"Reset failed: {plain(exc)}")

    def _on_create_invite_link(self, _event: wx.CommandEvent) -> None:
        dlg = CreateInviteLinkDialog(self)
        try:
            if dlg.ShowModal() == wx.ID_OK:
                name, limit, approval = dlg.get_values()
                self._run_async(self._create_link_async(name, limit, approval))
        finally:
            dlg.Destroy()

    async def _create_link_async(self, name: str, limit: int, approval: bool) -> None:
        try:
            res = await self._chat_svc.create_chat_invite_link(
                self._chat_id,
                name=name,
                member_limit=limit,
                creates_join_request=approval,
            )
            url = str((res or {}).get("invite_link", "") or "")
            if url:
                wx.CallAfter(_copy_to_clipboard, url)
            wx.CallAfter(self._set_links_status, "New invite link created and copied.")
            await self._load_invite_links()
        except Exception as exc:
            wx.CallAfter(self._set_links_status, f"Create failed: {plain(exc)}")

    def _on_copy_selected_link(self, _event: wx.CommandEvent) -> None:
        idx = self._links_list.GetSelection()
        if 0 <= idx < len(self._invite_links):
            url = str(self._invite_links[idx].get("invite_link", "") or "")
            if _copy_to_clipboard(url):
                self._set_links_status("Invite link copied.")

    def _on_revoke_selected_link(self, _event: wx.CommandEvent) -> None:
        idx = self._links_list.GetSelection()
        if not (0 <= idx < len(self._invite_links)):
            return
        url = str(self._invite_links[idx].get("invite_link", "") or "")
        if (
            wx.MessageBox(
                f"Revoke this invite link?\n{url}",
                "Revoke Link",
                wx.YES_NO | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._revoke_link_async(url))

    async def _revoke_link_async(self, url: str) -> None:
        try:
            await self._chat_svc.revoke_chat_invite_link(self._chat_id, url)
            wx.CallAfter(self._set_links_status, "Invite link revoked.")
            await self._load_invite_links()
        except Exception as exc:
            wx.CallAfter(self._set_links_status, f"Revoke failed: {plain(exc)}")

    # --- Permissions ---

    def _on_apply_permissions(self, _event: wx.CommandEvent) -> None:
        updates = {key: bool(cb.GetValue()) for key, cb in self._perm_cbs.items()}
        if self._perm_status is not None:
            self._perm_status.SetLabel("Applying...")
        self._run_async(self._apply_permissions_async(updates))

    async def _apply_permissions_async(self, updates: dict[str, bool]) -> None:
        try:
            await self._chat_svc.set_chat_permissions(self._chat_id, updates)
            if self._slow_mode_choice is not None:
                slow_mode = _SLOW_MODE_OPTIONS[max(0, self._slow_mode_choice.GetSelection())][1]
                if slow_mode != self._initial_slow_mode:
                    await self._chat_svc.set_chat_slow_mode_delay(self._chat_id, slow_mode)
                    self._initial_slow_mode = slow_mode
            wx.CallAfter(self._set_perm_status, "Permissions updated.")
        except Exception as exc:
            wx.CallAfter(self._set_perm_status, f"Failed: {plain(exc)}")

    def _set_perm_status(self, text: str) -> None:
        if self and not self.IsBeingDeleted() and self._perm_status is not None:
            self._perm_status.SetLabel(text)

    # --- Actions ---

    def _on_add_member(self, _event: wx.CommandEvent) -> None:
        self._run_async(self._pick_and_add_member())

    async def _pick_and_add_member(self) -> None:
        try:
            contacts = await self._chat_svc.get_contacts()
        except Exception as exc:
            wx.CallAfter(self._set_actions_status, f"Failed to load contacts: {plain(exc)}")
            return
        if not contacts:
            wx.CallAfter(self._set_actions_status, "No contacts found.")
            return
        labels = [
            " ".join(p for p in (str(u.get("first_name", "")), str(u.get("last_name", ""))) if p).strip()
            or f"User {u.get('id')}"
            for u in contacts
        ]

        def _choose() -> None:
            if not self:
                return
            with wx.SingleChoiceDialog(self, "Choose a contact to add:", "Add Member", labels) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    uid = int(contacts[dlg.GetSelection()]["id"])
                    self._run_async(self._add_member_async(uid))

        wx.CallAfter(_choose)

    async def _add_member_async(self, uid: int) -> None:
        try:
            await self._chat_svc.add_chat_members(self._chat_id, [uid])
            wx.CallAfter(self._set_actions_status, "Member added.")
        except Exception as exc:
            wx.CallAfter(self._set_actions_status, f"Add member failed: {plain(exc)}")

    def _on_unpin_all(self, _event: wx.CommandEvent) -> None:
        if (
            wx.MessageBox(
                "Unpin all pinned messages in this chat?",
                "Unpin All",
                wx.YES_NO | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._unpin_all_async())

    async def _unpin_all_async(self) -> None:
        try:
            await self._chat_svc.unpin_all_messages(self._chat_id)
            wx.CallAfter(self._set_actions_status, "All messages unpinned.")
        except Exception as exc:
            wx.CallAfter(self._set_actions_status, f"Unpin all failed: {plain(exc)}")

    def _on_copy_chat_id(self, _event: wx.CommandEvent) -> None:
        if _copy_to_clipboard(str(self._chat_id)):
            self._set_actions_status(f"Copied chat ID {self._chat_id}.")

    def _set_actions_status(self, text: str) -> None:
        if self and not self.IsBeingDeleted():
            self._actions_status.SetLabel(text)

    def _on_leave(self, _event: wx.CommandEvent) -> None:
        noun = "channel" if self._is_channel else "group"
        if (
            wx.MessageBox(
                f"Leave this {noun}?",
                f"Leave {noun.title()}",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            == wx.YES
        ):
            self._set_actions_status("Leaving...")
            self._run_async(self._leave_async())

    async def _leave_async(self) -> None:
        try:
            await self._chat_svc.leave_chat(self._chat_id)
        except Exception as exc:
            wx.CallAfter(self._set_actions_status, f"Leave failed: {plain(exc)}")
            return

        def _done() -> None:
            if self and not self.IsBeingDeleted():
                self.Close()
            if self._on_left_chat is not None:
                self._on_left_chat()

        wx.CallAfter(_done)

    def _on_clear(self, _event: wx.CommandEvent) -> None:
        if (
            wx.MessageBox(
                "Clear all chat history?",
                "Clear History",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            == wx.YES
        ):
            self._set_actions_status("Clearing history...")
            self._run_async(self._clear_async())

    async def _clear_async(self) -> None:
        try:
            await self._chat_svc.delete_chat_history(self._chat_id, remove_from_chat_list=False)
            wx.CallAfter(self._set_actions_status, "Chat history cleared.")
        except Exception as exc:
            wx.CallAfter(self._set_actions_status, f"Clear history failed: {plain(exc)}")
