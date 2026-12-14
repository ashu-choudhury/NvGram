"""Accessible tabbed Profile Info dialog with unlimited lazy searchable tabs."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import wx
import wx.dataview as dv

from nvgram.core.event_bus import EventBus
from nvgram.core.events import FileDownloadProgress, SpeechAnnounceRequested
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService, format_user_status
from nvgram.ui.message_formatting import format_message_preview
from nvgram.services.message_service import MessageService
from nvgram.services.secret_chat_service import SecretChatService


class _LazyRowsModel(dv.DataViewVirtualListModel):
    """Generic lazy virtual list model for Members, Media/Files, and Common Groups."""

    def __init__(self) -> None:
        super().__init__(0)
        self.labels: list[str] = []

    def GetColumnCount(self) -> int:  # noqa: N802
        return 1

    def GetColumnType(self, col: int) -> str:  # noqa: N802
        return "string"

    def GetValueByRow(self, row: int, col: int) -> str:  # noqa: N802
        return self.labels[row] if 0 <= row < len(self.labels) else ""

    def set_labels(self, labels: list[str]) -> None:
        self.labels = labels
        self.Reset(len(labels))

    def append_labels(self, more: list[str]) -> None:
        for lbl in more:
            self.labels.append(lbl)
            self.RowAppended()


class _LazyListCtrl(dv.DataViewCtrl):
    """Native GtkTreeView virtual list with resize and selection helpers."""

    def __init__(self, parent: wx.Window, name: str) -> None:
        super().__init__(parent, style=dv.DV_SINGLE | dv.DV_NO_HEADER)
        self.SetName(name)
        self.model = _LazyRowsModel()
        self.AssociateModel(self.model)
        self._col = self.AppendTextColumn(name, 0, width=480)
        self.Bind(wx.EVT_SIZE, self._on_resize)

    def _on_resize(self, event: wx.SizeEvent) -> None:
        self._col.SetWidth(max(200, self.GetClientSize().width - 24))
        event.Skip()

    def selected_index(self) -> int:
        item = self.GetSelection()
        return self.model.GetRow(item) if item.IsOk() else -1


class _MediaTabPanel(wx.Panel):
    """Unlimited lazy-loaded, searchable tab for Files, Music, Videos, Photos, or Links."""

    def __init__(
        self,
        parent: wx.Window,
        title: str,
        filter_type: str,
        chat_id: int,
        bus: EventBus,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(parent)
        self._filter_type = filter_type
        self._chat_id = chat_id
        self._bus = bus
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._messages: list[dict[str, Any]] = []
        self._file_progress: dict[int, FileDownloadProgress] = {}
        self._loading = False
        self._exhausted = False
        self._query = ""

        sizer = wx.BoxSizer(wx.VERTICAL)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_lbl = wx.StaticText(self, label="&Search:")
        self._search_ctrl = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self._search_ctrl.SetName(f"Search {title}")
        self._search_ctrl.SetHint(f"Search {title.lower()}...")
        search_btn = wx.Button(self, label="&Go")
        search_row.Add(search_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        search_row.Add(self._search_ctrl, 1, wx.RIGHT, 6)
        search_row.Add(search_btn, 0)
        sizer.Add(search_row, 0, wx.ALL | wx.EXPAND, 8)

        self._list = _LazyListCtrl(self, title)
        sizer.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        self.SetSizer(sizer)

        self._search_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_search)
        search_btn.Bind(wx.EVT_BUTTON, self._on_search)
        self._list.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_select)
        self._list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, lambda _e: self._download_selected())
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_key)
        self._list.Bind(wx.EVT_CONTEXT_MENU, self._on_context_menu)

        self._unsub = self._bus.subscribe_ui(FileDownloadProgress, self._on_file_progress)
        self._run_async(self._fetch_next_page(reset=True))

    def cleanup(self) -> None:
        self._unsub()

    def _on_search(self, _event: wx.Event) -> None:
        self._query = self._search_ctrl.GetValue().strip()
        self._exhausted = False
        self._run_async(self._fetch_next_page(reset=True))

    def _on_select(self, event: dv.DataViewEvent) -> None:
        idx = self._list.selected_index()
        if idx >= len(self._messages) - 5 and not self._loading and not self._exhausted:
            self._run_async(self._fetch_next_page(reset=False))
        event.Skip()

    async def _fetch_next_page(self, *, reset: bool) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            from_id = 0 if reset or not self._messages else int(self._messages[-1]["id"])
            batch = await self._msg_svc.search_chat_messages(
                self._chat_id,
                self._query,
                from_message_id=from_id,
                limit=50,
                filter_type=self._filter_type,
            )
            wx.CallAfter(self._apply_batch, batch, reset)
        except Exception:
            pass
        finally:
            self._loading = False

    def _apply_batch(self, batch: list[dict[str, Any]], reset: bool) -> None:
        if reset:
            self._messages = []
            self._list.model.set_labels([])
        if not batch:
            self._exhausted = True
            return
        existing = {int(m["id"]) for m in self._messages}
        new_msgs = [m for m in batch if int(m["id"]) not in existing]
        if not new_msgs:
            self._exhausted = True
            return
        self._messages.extend(new_msgs)
        labels = [self._format_item(m) for m in new_msgs]
        if reset:
            self._list.model.set_labels(labels)
        else:
            self._list.model.append_labels(labels)

    @staticmethod
    def _extract_file(msg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        content = msg.get("content", {})
        match content.get("@type"):
            case "messageDocument":
                d = content.get("document", {})
                return d.get("document"), d.get("file_name") or "document"
            case "messageAudio":
                a = content.get("audio", {})
                return a.get("audio"), a.get("file_name") or a.get("title") or "audio.mp3"
            case "messageVoiceNote":
                return content.get("voice_note", {}).get("voice"), "voice.ogg"
            case "messageVideo":
                v = content.get("video", {})
                return v.get("video"), v.get("file_name") or "video.mp4"
            case "messagePhoto":
                sizes = content.get("photo", {}).get("sizes", [])
                return (sizes[-1].get("photo"), "photo.jpg") if sizes else (None, "")
        return None, ""

    def _format_item(self, msg: dict[str, Any]) -> str:
        content = msg.get("content", {})
        ctype = content.get("@type", "")
        f_obj, name = self._extract_file(msg)
        if ctype == "messageText":
            base = format_message_preview(msg, max_len=120)
        else:
            base = name or format_message_preview(msg, max_len=120)

        if f_obj is not None:
            fid = int(f_obj.get("id", 0))
            expected = int(f_obj.get("expected_size", 0) or f_obj.get("size", 0))
            prog = self._file_progress.get(fid)
            if prog and prog.is_downloading_active and prog.expected_size > 0:
                dl_mb = prog.downloaded_size / (1024 * 1024)
                tot_mb = prog.expected_size / (1024 * 1024)
                pct = int((prog.downloaded_size / prog.expected_size) * 100)
                return f"{base} — Downloading {dl_mb:.1f} MB / {tot_mb:.1f} MB ({pct}%)"
            if (prog and prog.is_downloading_completed) or f_obj.get("local", {}).get("is_downloading_completed"):
                mb = expected / (1024 * 1024)
                return f"{base} — Downloaded ({mb:.1f} MB)" if expected else f"{base} — Downloaded"
            if expected > 0:
                return f"{base} ({expected / (1024 * 1024):.1f} MB)"
        return base

    def _on_file_progress(self, event: FileDownloadProgress) -> None:
        self._file_progress[event.file_id] = event
        for idx, m in enumerate(self._messages):
            f_obj, _ = self._extract_file(m)
            if f_obj is not None and int(f_obj.get("id", 0)) == event.file_id:
                if event.is_downloading_completed:
                    f_obj.setdefault("local", {})["path"] = event.local_path
                    f_obj["local"]["is_downloading_completed"] = True
                self._list.model.labels[idx] = self._format_item(m)
                self._list.model.RowChanged(idx)
                break

    def _on_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._download_selected()
        elif event.ControlDown() and code == ord("S"):
            self._save_as_selected()
        elif code == wx.WXK_DELETE:
            self._delete_local_selected()
        else:
            event.Skip()

    def _on_context_menu(self, _event: wx.ContextMenuEvent) -> None:
        idx = self._list.selected_index()
        if not (0 <= idx < len(self._messages)):
            return
        f_obj, _ = self._extract_file(self._messages[idx])
        if f_obj is None:
            return
        menu = wx.Menu()
        m_dl = menu.Append(wx.ID_ANY, "Do&wnload\tEnter")
        m_save = menu.Append(wx.ID_ANY, "&Save As...\tCtrl+S")
        m_del = menu.Append(wx.ID_ANY, "De&lete Local File\tDel")
        self.Bind(wx.EVT_MENU, lambda _e: self._download_selected(), m_dl)
        self.Bind(wx.EVT_MENU, lambda _e: self._save_as_selected(), m_save)
        self.Bind(wx.EVT_MENU, lambda _e: self._delete_local_selected(), m_del)
        self._list.PopupMenu(menu)
        menu.Destroy()

    def _download_selected(self) -> None:
        idx = self._list.selected_index()
        if 0 <= idx < len(self._messages):
            f_obj, _ = self._extract_file(self._messages[idx])
            if f_obj is not None:
                self._run_async(self._msg_svc.start_download_file(int(f_obj["id"])))

    def _save_as_selected(self) -> None:
        idx = self._list.selected_index()
        if not (0 <= idx < len(self._messages)):
            return
        f_obj, default_name = self._extract_file(self._messages[idx])
        if f_obj is None:
            return
        dlg = wx.FileDialog(
            self,
            "Save File As",
            defaultFile=default_name,
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        )
        if dlg.ShowModal() == wx.ID_OK:
            dest = dlg.GetPath()
            self._run_async(self._download_and_save(int(f_obj["id"]), dest))
        dlg.Destroy()

    async def _download_and_save(self, file_id: int, dest_path: str) -> None:
        downloaded = await self._msg_svc.download_file(file_id)
        src = downloaded.get("local", {}).get("path", "")
        if src and Path(src).is_file():
            shutil.copy2(src, dest_path)
            await self._bus.publish(SpeechAnnounceRequested("File saved", False))

    def _delete_local_selected(self) -> None:
        idx = self._list.selected_index()
        if not (0 <= idx < len(self._messages)):
            return
        f_obj, _ = self._extract_file(self._messages[idx])
        if f_obj is not None:
            fid = int(f_obj["id"])
            self._file_progress.pop(fid, None)
            f_obj.setdefault("local", {})["is_downloading_completed"] = False
            self._run_async(self._msg_svc.delete_file(fid))
            self._list.model.labels[idx] = self._format_item(self._messages[idx])
            self._list.model.RowChanged(idx)


class ProfileDialog(wx.Dialog):
    """Profile Info dialog with Info, unlimited lazy Members, Files, Music, Media, Links, Groups."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        bus: EventBus,
        client: ClientService,
        chat_svc: ChatService,
        msg_svc: MessageService,
        secret_svc: SecretChatService,
        run_async: Callable[[Any], None],
        on_open_chat: Callable[[int], None] | None = None,
    ) -> None:
        chat = client.chats.get(chat_id, {})
        title = chat.get("title", f"Chat {chat_id}")
        super().__init__(parent, title=f"Profile — {title}", size=(620, 480))
        self._chat_id = chat_id
        self._bus = bus
        self._client = client
        self._chat_svc = chat_svc
        self._msg_svc = msg_svc
        self._secret_svc = secret_svc
        self._run_async = run_async
        self._on_open_chat = on_open_chat
        self._common_groups: list[dict[str, Any]] = []
        self._media_tabs: list[_MediaTabPanel] = []
        self._members_offset = 0
        self._members_loading = False
        self._members_exhausted = False

        notebook = wx.Notebook(self)

        # Tab 1: Info
        info_panel = wx.Panel(notebook)
        info_sizer = wx.BoxSizer(wx.VERTICAL)
        self._info_text = wx.TextCtrl(
            info_panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.BORDER_NONE
        )
        self._info_text.SetName("Profile Information")
        info_sizer.Add(self._info_text, 1, wx.ALL | wx.EXPAND, 10)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self._mute_btn = wx.Button(info_panel, label="Toggle &Mute")
        self._secret_btn = wx.Button(info_panel, label="Start &Secret Chat")
        self._block_btn = wx.Button(info_panel, label="&Block User")
        btn_row.Add(self._mute_btn, 0, wx.RIGHT, 8)
        btn_row.Add(self._secret_btn, 0, wx.RIGHT, 8)
        btn_row.Add(self._block_btn, 0)
        info_sizer.Add(btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        info_panel.SetSizer(info_sizer)
        notebook.AddPage(info_panel, "Info")

        ctype = chat.get("type", {})
        ctype_name = ctype.get("@type", "")

        # Tab 2: Members (unlimited lazy DataViewCtrl for Groups / Supergroups)
        self._members_list: _LazyListCtrl | None = None
        self._supergroup_id: int | None = None
        if ctype_name in ("chatTypeBasicGroup", "chatTypeSupergroup"):
            members_panel = wx.Panel(notebook)
            m_sizer = wx.BoxSizer(wx.VERTICAL)
            self._members_list = _LazyListCtrl(members_panel, "Members")
            m_sizer.Add(self._members_list, 1, wx.ALL | wx.EXPAND, 8)
            members_panel.SetSizer(m_sizer)
            notebook.AddPage(members_panel, "Members")
            if ctype_name == "chatTypeSupergroup":
                self._supergroup_id = int(ctype["supergroup_id"])
                self._members_list.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_member_select)

        # Tabs 3–7: Files, Music, Voice & Video, Photos, Links (each unlimited lazy + searchable)
        for tab_title, f_type in (
            ("Files", "searchMessagesFilterDocument"),
            ("Music", "searchMessagesFilterAudio"),
            ("Voice & Video", "searchMessagesFilterVoiceAndVideoNote"),
            ("Photos", "searchMessagesFilterPhoto"),
            ("Links", "searchMessagesFilterUrl"),
        ):
            tab = _MediaTabPanel(notebook, tab_title, f_type, chat_id, bus, msg_svc, run_async)
            self._media_tabs.append(tab)
            notebook.AddPage(tab, tab_title)

        # Common Groups tab (for Private Chats)
        self._groups_list: _LazyListCtrl | None = None
        if ctype_name == "chatTypePrivate":
            groups_panel = wx.Panel(notebook)
            g_sizer = wx.BoxSizer(wx.VERTICAL)
            self._groups_list = _LazyListCtrl(groups_panel, "Common Groups")
            g_sizer.Add(self._groups_list, 1, wx.ALL | wx.EXPAND, 8)
            groups_panel.SetSizer(g_sizer)
            notebook.AddPage(groups_panel, "Groups")
            self._groups_list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, self._on_open_selected_group)
            self._groups_list.Bind(wx.EVT_KEY_DOWN, self._on_groups_key)
            self._groups_list.Bind(wx.EVT_CONTEXT_MENU, self._on_groups_context_menu)

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(notebook, 1, wx.ALL | wx.EXPAND, 8)
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        root.Add(close_btn, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
        self.SetSizer(root)

        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_toggle_mute)
        self._secret_btn.Bind(wx.EVT_BUTTON, self._on_start_secret)
        self._block_btn.Bind(wx.EVT_BUTTON, self._on_block)

        self._user_id = int(ctype["user_id"]) if ctype_name == "chatTypePrivate" else None
        self._populate_initial(chat)
        if self._user_id is not None:
            self._run_async(self._load_user_details(self._user_id))
        else:
            self._secret_btn.Hide()
            self._block_btn.Hide()
            if self._supergroup_id is not None:
                self._run_async(self._load_supergroup_info_and_members(self._supergroup_id))
            elif ctype_name == "chatTypeBasicGroup":
                self._run_async(self._load_basic_group_details(int(ctype["basic_group_id"])))

    def _on_close(self, event: wx.CloseEvent) -> None:
        for tab in self._media_tabs:
            tab.cleanup()
        event.Skip()

    def _populate_initial(self, chat: dict[str, Any]) -> None:
        lines = [f"Name: {chat.get('title', 'Unknown')}"]
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0
        lines.append(f"Notifications: {'Muted' if muted else 'Enabled'}")
        if self._user_id and self._user_id in self._client.users:
            user = self._client.users[self._user_id]
            lines.append(f"Status: {format_user_status(user.get('status'))}")
            if uname := user.get("usernames", {}).get("editable_username"):
                lines.append(f"Username: @{uname}")
            if phone := user.get("phone_number"):
                lines.append(f"Phone: +{phone}")
        elif online := self._client.online_counts.get(self._chat_id):
            lines.append(f"Online now: {online}")
        self._info_text.SetValue("\n".join(lines))

    async def _load_user_details(self, user_id: int) -> None:
        try:
            full = await self._chat_svc.get_user_full_info(user_id)
            all_common: list[dict[str, Any]] = []
            offset_id = 0
            while True:
                batch = await self._chat_svc.get_common_groups(user_id, offset_chat_id=offset_id, limit=100)
                if not batch:
                    break
                all_common.extend(batch)
                offset_id = int(batch[-1]["id"])
                if len(batch) < 100:
                    break
            bio = full.get("bio", {}).get("text", "")
            wx.CallAfter(self._apply_user_loaded, bio, all_common)
        except Exception:
            pass

    def _apply_user_loaded(self, bio: str, common_groups: list[dict[str, Any]]) -> None:
        if bio:
            self._info_text.AppendText(f"\nBio: {bio}")
        self._common_groups = common_groups
        if self._groups_list is not None:
            self._groups_list.model.set_labels(
                [grp.get("title", f"Group {grp.get('id')}") for grp in common_groups]
            )

    def _on_member_select(self, event: dv.DataViewEvent) -> None:
        if (
            self._members_list is not None
            and self._supergroup_id is not None
            and not self._members_loading
            and not self._members_exhausted
            and self._members_list.selected_index() >= len(self._members_list.model.labels) - 10
        ):
            self._run_async(self._fetch_more_supergroup_members(self._supergroup_id))
        event.Skip()

    async def _load_supergroup_info_and_members(self, sg_id: int) -> None:
        try:
            full = await self._chat_svc.get_supergroup_full_info(sg_id)
            wx.CallAfter(self._apply_group_info, full)
            await self._fetch_more_supergroup_members(sg_id)
        except Exception:
            pass

    async def _fetch_more_supergroup_members(self, sg_id: int) -> None:
        if self._members_loading or self._members_exhausted:
            return
        self._members_loading = True
        try:
            members = await self._chat_svc.get_supergroup_members(
                sg_id, offset=self._members_offset, limit=200
            )
            if not members:
                self._members_exhausted = True
                return
            self._members_offset += len(members)
            if len(members) < 200:
                self._members_exhausted = True
            labels = self._format_members(members)
            wx.CallAfter(self._append_members, labels)
        finally:
            self._members_loading = False

    async def _load_basic_group_details(self, bg_id: int) -> None:
        try:
            full = await self._chat_svc.get_basic_group_full_info(bg_id)
            wx.CallAfter(self._apply_group_info, full)
            wx.CallAfter(self._append_members, self._format_members(full.get("members", [])))
        except Exception:
            pass

    def _apply_group_info(self, full: dict[str, Any]) -> None:
        if desc := full.get("description"):
            self._info_text.AppendText(f"\nDescription: {desc}")
        if count := full.get("member_count"):
            self._info_text.AppendText(f"\nTotal Members: {count}")

    def _format_members(self, members: list[dict[str, Any]]) -> list[str]:
        labels: list[str] = []
        for m in members:
            mid = m.get("member_id", {})
            if mid.get("@type") == "messageSenderUser":
                uid = int(mid["user_id"])
                user = self._client.users.get(uid, {})
                name = user.get("first_name", f"User {uid}")
                status = format_user_status(user.get("status"))
                labels.append(f"{name} — {status}")
        return labels

    def _append_members(self, labels: list[str]) -> None:
        if self._members_list is not None and labels:
            self._members_list.model.append_labels(labels)

    def _on_groups_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_open_selected_group(event)
        else:
            event.Skip()

    def _on_open_selected_group(self, _event: wx.Event) -> None:
        if self._groups_list is None or self._on_open_chat is None:
            return
        idx = self._groups_list.selected_index()
        if 0 <= idx < len(self._common_groups):
            target_id = int(self._common_groups[idx]["id"])
            self.EndModal(wx.ID_OK)
            self._on_open_chat(target_id)

    def _on_groups_context_menu(self, _event: wx.ContextMenuEvent) -> None:
        if self._groups_list is None:
            return
        idx = self._groups_list.selected_index()
        if not (0 <= idx < len(self._common_groups)):
            return
        gid = int(self._common_groups[idx]["id"])
        menu = wx.Menu()
        m_open = menu.Append(wx.ID_ANY, "&Open Group\tEnter")
        m_mute = menu.Append(wx.ID_ANY, "&Mute Forever")
        m_arch = menu.Append(wx.ID_ANY, "&Archive Group")
        self.Bind(wx.EVT_MENU, self._on_open_selected_group, m_open)
        self.Bind(
            wx.EVT_MENU,
            lambda _e: self._run_async(self._chat_svc.set_chat_notification_settings(gid, 2147483647)),
            m_mute,
        )
        self.Bind(
            wx.EVT_MENU,
            lambda _e: self._run_async(self._chat_svc.move_chat_to_archive(gid, True)),
            m_arch,
        )
        self._groups_list.PopupMenu(menu)
        menu.Destroy()

    def _on_toggle_mute(self, _event: wx.CommandEvent) -> None:
        chat = self._client.chats.get(self._chat_id, {})
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0
        self._run_async(
            self._chat_svc.set_chat_notification_settings(self._chat_id, 0 if muted else 2147483647)
        )
        self.Close()

    def _on_start_secret(self, _event: wx.CommandEvent) -> None:
        if self._user_id is not None:
            self._run_async(self._secret_svc.create_secret_chat(self._user_id))
            self.Close()

    def _on_block(self, _event: wx.CommandEvent) -> None:
        if self._user_id is not None:
            self._run_async(self._chat_svc.block_user(self._user_id, block=True))
            self.Close()
