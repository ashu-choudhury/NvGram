"""Accessible tabbed Profile Info dialog with unlimited lazy searchable tabs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import wx
import wx.dataview as dv

from nvgram.core.event_bus import EventBus
from nvgram.core.events import FileDownloadProgress, SpeechAnnounceRequested
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService, format_user_status
from nvgram.ui.file_dialogs import copy_saved_file, prompt_save_file
from nvgram.ui.message_formatting import format_message_preview
from nvgram.ui.group_manage_dialog import GroupManageDialog
from nvgram.ui.menu_utils import extract_invite_link, popup_menu_at
from nvgram.services.message_service import MessageService
from nvgram.services.secret_chat_service import SecretChatService
from nvgram.core.user_message import plain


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
        on_jump_to_message: Callable[[int, int], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._filter_type = filter_type
        self._chat_id = chat_id
        self._bus = bus
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._on_jump_to_message = on_jump_to_message
        self._messages: list[dict[str, Any]] = []
        self._file_progress: dict[int, FileDownloadProgress] = {}
        self._loading = False
        self._exhausted = False
        self._query = ""
        self._search_gen = 0
        self._search_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_search_timer, self._search_timer)

        sizer = wx.BoxSizer(wx.VERTICAL)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_lbl = wx.StaticText(self, label="&Search:")
        self._search_ctrl = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self._search_ctrl.SetName(f"Search {title}")
        self._search_ctrl.SetHint(f"Search {title.lower()}...")
        search_row.Add(search_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        search_row.Add(self._search_ctrl, 1, wx.EXPAND)
        sizer.Add(search_row, 0, wx.ALL | wx.EXPAND, 8)

        self._list = _LazyListCtrl(self, title)
        sizer.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        self._status_lbl = wx.StaticText(self, label="")
        sizer.Add(self._status_lbl, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self._action_btn = wx.Button(self, label="Download")
        self._action_btn.Disable()
        self._action_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_primary_action())
        btn_row.Add(self._action_btn, 0, wx.RIGHT, 6)
        self._jump_btn: wx.Button | None = None
        if on_jump_to_message is not None:
            self._jump_btn = wx.Button(self, label="&Show in Chat")
            self._jump_btn.Disable()
            self._jump_btn.Bind(wx.EVT_BUTTON, lambda _e: self._jump_selected())
            btn_row.Add(self._jump_btn, 0, wx.RIGHT, 6)
        self._retry_btn = wx.Button(self, label="&Retry")
        self._retry_btn.Hide()
        self._retry_btn.Bind(wx.EVT_BUTTON, self._on_retry_page)
        btn_row.Add(self._retry_btn, 0)
        sizer.Add(btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self.SetSizer(sizer)

        self._search_ctrl.Bind(wx.EVT_TEXT, self._on_search_text_changed)
        self._search_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_search)
        self._search_ctrl.Bind(wx.EVT_KEY_DOWN, self._on_search_key)
        self._list.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_select)
        self._list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, lambda _e: self._on_primary_action())
        self._list.Bind(wx.EVT_KEY_DOWN, self._on_key)
        self._list.Bind(wx.EVT_CONTEXT_MENU, self._on_context_menu)

        self._unsub = self._bus.subscribe_ui(FileDownloadProgress, self._on_file_progress)
        self._run_async(self._fetch_next_page(reset=True, gen=self._search_gen))

    def cleanup(self) -> None:
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        self._unsub()

    def _on_search_text_changed(self, _event: wx.CommandEvent) -> None:
        # Unigram ProfilePage.xaml.cs SearchField_TextChanged pattern (debounced).
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        self._search_timer.StartOnce(250)

    def _on_search_timer(self, _event: wx.TimerEvent) -> None:
        self._trigger_search()

    def _on_search_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_DOWN and self._messages:
            self._list.SetFocus()
            self._list.Select(self._list.model.GetItem(0))
            return
        event.Skip()

    def _on_search(self, _event: wx.Event) -> None:
        if self._search_timer.IsRunning():
            self._search_timer.Stop()
        self._trigger_search()

    def _trigger_search(self) -> None:
        new_query = self._search_ctrl.GetValue().strip()
        if new_query == self._query and (self._messages or self._exhausted):
            return
        self._query = new_query
        self._exhausted = False
        self._search_gen += 1
        self._loading = False
        self._run_async(self._fetch_next_page(reset=True, gen=self._search_gen))

    def _on_select(self, event: dv.DataViewEvent) -> None:
        idx = self._list.selected_index()
        if idx >= len(self._messages) - 5 and not self._loading and not self._exhausted:
            self._run_async(self._fetch_next_page(reset=False, gen=self._search_gen))
        self._update_action_button()
        event.Skip()

    async def _fetch_next_page(self, *, reset: bool, gen: int | None = None) -> None:
        if self._loading and not reset:
            return
        if gen is None:
            gen = self._search_gen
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
            if gen != self._search_gen:
                return
            wx.CallAfter(self._apply_batch, batch, reset, gen)
        except Exception as exc:
            if gen == self._search_gen:
                self._loading = False
            wx.CallAfter(self._report_page_error, str(exc), gen)

    def _on_retry_page(self, _event: wx.CommandEvent) -> None:
        self._retry_btn.Hide()
        self._status_lbl.SetLabel("Loading...")
        self.Layout()
        reset = not bool(self._messages)
        self._run_async(self._fetch_next_page(reset=reset, gen=self._search_gen))

    def _report_page_error(self, message: str, gen: int) -> None:
        if not self or self.IsBeingDeleted() or gen != self._search_gen:
            return
        self._loading = False
        self._status_lbl.SetLabel(f"Could not load more items: {message}")
        self._retry_btn.Show()
        self.Layout()
        self._bus.publish_soon(SpeechAnnounceRequested(f"Could not load more items. {message}", True))

    def _apply_batch(
        self, batch: list[dict[str, Any]], reset: bool, gen: int | None = None
    ) -> None:
        if not self or self.IsBeingDeleted():
            return
        if gen is not None and gen != self._search_gen:
            return
        self._loading = False
        self._retry_btn.Hide()
        self._status_lbl.SetLabel("")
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
        self._update_action_button()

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
                return (content.get("voice_note") or {}).get("voice"), "voice.ogg"
            case "messageVideoNote":
                return (content.get("video_note") or {}).get("video"), "video_note.mp4"
            case "messageVideo":
                v = content.get("video") or {}
                return v.get("video"), v.get("file_name") or "video.mp4"
            case "messagePhoto":
                sizes = (content.get("photo") or {}).get("sizes") or []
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
        if not self or self.IsBeingDeleted():
            return
        self._file_progress[event.file_id] = event
        for idx, m in enumerate(self._messages):
            f_obj, _ = self._extract_file(m)
            if f_obj is not None and int(f_obj.get("id", 0)) == event.file_id:
                local = f_obj.setdefault("local", {})
                local["is_downloading_active"] = event.is_downloading_active
                if event.is_downloading_completed:
                    local["path"] = event.local_path
                    local["is_downloading_completed"] = True
                self._list.model.labels[idx] = self._format_item(m)
                self._list.model.RowChanged(idx)
                if idx == self._list.selected_index():
                    self._update_action_button()
                break

    def _file_state(self, msg: dict[str, Any]) -> tuple[str, int, str]:
        f_obj, _ = self._extract_file(msg)
        if f_obj is None:
            return ("none", 0, "")
        fid = int(f_obj.get("id", 0))
        local = f_obj.get("local", {})
        prog = self._file_progress.get(fid)
        path = (prog.local_path if prog and prog.local_path else "") or str(local.get("path", ""))
        completed = (prog is not None and prog.is_downloading_completed) or bool(local.get("is_downloading_completed"))
        if completed and path and Path(path).is_file():
            return ("open", fid, path)
        active = (prog is not None and prog.is_downloading_active) or bool(local.get("is_downloading_active"))
        if active:
            return ("cancel", fid, "")
        return ("download", fid, "")

    def _update_action_button(self) -> None:
        idx = self._list.selected_index()
        has_sel = 0 <= idx < len(self._messages)
        if self._jump_btn is not None:
            self._jump_btn.Enable(has_sel)
        if not has_sel:
            self._action_btn.SetLabel("Download")
            self._action_btn.Disable()
            return
        state, _, _ = self._file_state(self._messages[idx])
        if state == "open":
            self._action_btn.SetLabel("Open")
            self._action_btn.Enable()
        elif state == "cancel":
            self._action_btn.SetLabel("Cancel")
            self._action_btn.Enable()
        elif state == "download":
            self._action_btn.SetLabel("Download")
            self._action_btn.Enable()
        else:
            if self._on_jump_to_message is not None:
                self._action_btn.SetLabel("Jump to Message")
                self._action_btn.Enable()
            else:
                self._action_btn.SetLabel("Download")
                self._action_btn.Disable()

    def _on_primary_action(self) -> None:
        idx = self._list.selected_index()
        if not (0 <= idx < len(self._messages)):
            return
        state, fid, path = self._file_state(self._messages[idx])
        if state == "none" and self._on_jump_to_message is not None:
            self._jump_to(int(self._messages[idx].get("id", 0)))
            return
        if state == "open" and path:
            p = Path(path)
            if p.suffix.lower() in {
                ".appimage", ".bat", ".cmd", ".com", ".desktop", ".exe",
                ".jar", ".js", ".jse", ".msi", ".ps1", ".py", ".scr", ".sh", ".vbs", ".wsf",
            }:
                if (
                    wx.MessageBox(
                        f"The file '{p.name}' can run code on your computer.\nOpen it anyway?",
                        "Security Warning",
                        wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                        self,
                    )
                    != wx.YES
                ):
                    return
            wx.LaunchDefaultApplication(str(p))
        elif state == "cancel" and fid:
            self._file_progress.pop(fid, None)
            f_obj, _ = self._extract_file(self._messages[idx])
            if f_obj is not None:
                f_obj.setdefault("local", {})["is_downloading_active"] = False
            self._run_async(self._msg_svc.pause_download(fid))
            self._update_action_button()
        elif state == "download" and fid:
            f_obj, _ = self._extract_file(self._messages[idx])
            if f_obj is not None:
                f_obj.setdefault("local", {})["is_downloading_active"] = True
            self._run_async(self._msg_svc.start_download_file(fid))
            self._update_action_button()

    def _on_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_context_menu, None)
        elif code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_primary_action()
        elif event.ControlDown() and code == ord("S"):
            self._save_as_selected()
        elif code == wx.WXK_DELETE:
            self._delete_local_selected()
        else:
            event.Skip()

    def _on_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        if not self or self.IsBeingDeleted():
            return
        idx = self._list.selected_index()
        if not (0 <= idx < len(self._messages)):
            return
        msg = self._messages[idx]
        f_obj, _ = self._extract_file(msg)
        msg_text = str(((msg.get("content") or {}).get("text") or {}).get("text", "") or "")
        invite_url = extract_invite_link(msg_text)
        if f_obj is None and self._on_jump_to_message is None and not invite_url:
            return
        menu = wx.Menu()
        # Unigram ProfileTabPage.cs Message_ContextRequested ordering: Show in Chat first.
        m_jump = menu.Append(wx.ID_ANY, "&Show in Chat") if self._on_jump_to_message is not None else None
        m_inv = menu.Append(wx.ID_ANY, "&Copy Invite Link") if invite_url else None
        state, _, _ = self._file_state(msg)
        primary_label = {"open": "&Open\tEnter", "cancel": "&Cancel Download\tEnter"}.get(state, "Do&wnload\tEnter")
        m_dl = menu.Append(wx.ID_ANY, primary_label) if f_obj is not None else None
        m_save = menu.Append(wx.ID_ANY, "&Save As...\tCtrl+S") if f_obj is not None else None
        m_del = menu.Append(wx.ID_ANY, "De&lete Local File\tDel") if f_obj is not None else None
        if m_jump is not None:
            menu.Bind(wx.EVT_MENU, lambda _e, mid=int(msg.get("id", 0)): self._jump_to(mid), m_jump)
        if m_inv is not None:
            menu.Bind(wx.EVT_MENU, lambda _e, u=invite_url: self._copy_value(u, "Invite Link"), m_inv)
        if m_dl is not None:
            menu.Bind(wx.EVT_MENU, lambda _e: self._on_primary_action(), m_dl)
        if m_save is not None:
            menu.Bind(wx.EVT_MENU, lambda _e: self._save_as_selected(), m_save)
        if m_del is not None:
            menu.Bind(wx.EVT_MENU, lambda _e: self._delete_local_selected(), m_del)
        popup_menu_at(self._list, menu)

    def _copy_value(self, text: str, label: str) -> None:
        if text and wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            self._bus.publish_soon(SpeechAnnounceRequested(f"Copied {label}", True))

    def _jump_selected(self) -> None:
        idx = self._list.selected_index()
        if 0 <= idx < len(self._messages):
            self._jump_to(int(self._messages[idx].get("id", 0)))

    def _jump_to(self, message_id: int) -> None:
        if self._on_jump_to_message is not None and message_id > 0:
            self._on_jump_to_message(self._chat_id, message_id)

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
        dest = prompt_save_file(self, "Save File As", default_file=default_name)
        if dest:
            self._run_async(self._download_and_save(int(f_obj["id"]), dest))

    async def _download_and_save(self, file_id: int, dest_path: str) -> None:
        try:
            downloaded = await self._msg_svc.download_file(file_id)
        except Exception as exc:
            await self._bus.publish(SpeechAnnounceRequested(f"Download failed. {plain(exc)}", True))
            return
        src = downloaded.get("local", {}).get("path", "")
        if not downloaded.get("local", {}).get("is_downloading_completed") or not src or not Path(src).is_file():
            await self._bus.publish(SpeechAnnounceRequested("Download incomplete. File was not saved.", True))
            return
        try:
            await asyncio.to_thread(copy_saved_file, src, dest_path)
        except OSError as exc:
            await self._bus.publish(SpeechAnnounceRequested(f"Could not save file. {plain(exc)}", True))
            return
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
        on_jump_to_message: Callable[[int, int], None] | None = None,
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
        self._on_jump_to_message = on_jump_to_message
        self._common_groups: list[dict[str, Any]] = []
        self._media_tabs: list[_MediaTabPanel] = []
        self._member_uids: list[int] = []
        self._member_statuses: list[dict[str, Any]] = []
        self._members_offset = 0
        self._members_loading = False
        self._members_exhausted = False

        notebook = wx.Notebook(self)
        self._notebook = notebook
        self._members_tab_idx: int | None = None
        self._info_rows: list[tuple[str, str]] = []
        self._info_description: str = ""
        self._info_note: str = ""
        self._info_member_count: int = 0
        self._info_invite_link: str = ""
        self._is_blocked: bool = False

        # Exact Unigram ProfileHeader.xaml layout: Title, Subtitle, and ProfileButtonsGrid action row above tabs
        header_panel = wx.Panel(self)
        header_col = wx.BoxSizer(wx.VERTICAL)
        self._header_title = wx.StaticText(header_panel, label=title)
        title_font = self._header_title.GetFont()
        title_font.MakeBold()
        title_font.SetPointSize(title_font.GetPointSize() + 3)
        self._header_title.SetFont(title_font)
        self._header_title.SetName(f"Profile title: {title}")
        self._header_subtitle = wx.StaticText(header_panel, label="")
        self._header_subtitle.SetName("Profile status")
        header_col.Add(self._header_title, 0, wx.EXPAND)
        header_col.Add(self._header_subtitle, 0, wx.TOP | wx.EXPAND, 2)

        btn_row = wx.WrapSizer(wx.HORIZONTAL)
        self._chat_btn = wx.Button(header_panel, label="Chat")
        self._edit_btn = wx.Button(header_panel, label="&Edit")
        self._edit_btn.SetName("Edit settings and invite links")
        self._edit_btn.SetToolTip("Edit title, description, invite links, and permissions")
        self._mute_btn = wx.Button(header_panel, label="Mute Notifications")
        self._secret_btn = wx.Button(header_panel, label="Start Secret Chat")
        self._block_btn = wx.Button(header_panel, label="Block User")
        self._more_btn = wx.Button(header_panel, label="&More Options")
        self._more_btn.SetName("More profile options")
        for btn in (
            self._chat_btn,
            self._edit_btn,
            self._mute_btn,
            self._secret_btn,
            self._block_btn,
            self._more_btn,
        ):
            btn_row.Add(btn, 0, wx.RIGHT | wx.TOP, 6)
        header_col.Add(btn_row, 0, wx.TOP | wx.EXPAND, 4)
        header_panel.SetSizer(header_col)

        # Tab 1: Info (structured accessible list instead of a read-only edit box)
        info_panel = wx.Panel(notebook)
        info_sizer = wx.BoxSizer(wx.VERTICAL)
        self._info_list = _LazyListCtrl(info_panel, "Profile Details")
        self._info_list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, lambda _e: self._copy_selected_info())
        self._info_list.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_info_select)
        self._info_list.Bind(wx.EVT_KEY_DOWN, self._on_info_key)
        self._info_list.Bind(wx.EVT_CONTEXT_MENU, self._on_info_context_menu)
        info_sizer.Add(self._info_list, 1, wx.ALL | wx.EXPAND, 8)
        self._details_retry_target: tuple[str, int] | None = None
        self._details_status = wx.StaticText(info_panel, label="")
        info_sizer.Add(self._details_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        info_btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self._copy_info_btn = wx.Button(info_panel, label="Copy &Value")
        self._copy_info_btn.SetName("Copy selected profile value")
        self._copy_info_btn.Disable()
        self._details_retry_btn = wx.Button(info_panel, label="&Retry Details")
        self._details_retry_btn.Hide()
        self._details_retry_btn.Bind(wx.EVT_BUTTON, self._on_retry_details)
        info_btn_row.Add(self._copy_info_btn, 0, wx.RIGHT, 6)
        info_btn_row.Add(self._details_retry_btn, 0)
        info_sizer.Add(info_btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        info_panel.SetSizer(info_sizer)
        notebook.AddPage(info_panel, "Info")

        ctype = chat.get("type", {})
        ctype_name = ctype.get("@type", "")
        my_user_id = int(getattr(client, "my_user_id", 0) or 0)
        if ctype_name == "chatTypePrivate":
            self._user_id: int | None = int(ctype["user_id"])
        elif ctype_name == "chatTypeSecret":
            sc_id = int(ctype.get("secret_chat_id", 0) or 0)
            sc = getattr(client, "secret_chats", {}).get(sc_id, {}) or {}
            sc_uid = int(sc.get("user_id", 0) or 0)
            self._user_id = sc_uid if sc_uid else None
        else:
            self._user_id = None
        target_user = client.users.get(self._user_id, {}) if self._user_id else {}
        is_bot_user = (target_user.get("type") or {}).get("@type") == "userTypeBot"
        is_saved_messages = self._user_id is not None and my_user_id > 0 and self._user_id == my_user_id

        self._chat_btn.Show(ctype_name == "chatTypePrivate" and self._on_open_chat is not None)
        self._chat_btn.Bind(wx.EVT_BUTTON, self._on_open_this_chat)
        self._secret_btn.Show(ctype_name == "chatTypePrivate" and not is_bot_user and not is_saved_messages)
        self._secret_btn.Bind(wx.EVT_BUTTON, self._on_start_secret)

        is_group = ctype_name in ("chatTypeBasicGroup", "chatTypeSupergroup")
        is_channel = False
        can_edit_group = False
        if ctype_name == "chatTypeSupergroup":
            sg_info = getattr(client, "supergroups", {}).get(int(ctype.get("supergroup_id", 0)), {}) or {}
            is_channel = bool(sg_info.get("is_channel", False))
            st_type = str((sg_info.get("status") or {}).get("@type", ""))
            can_edit_group = st_type in ("chatMemberStatusCreator", "chatMemberStatusAdministrator")
        elif ctype_name == "chatTypeBasicGroup":
            bg_info = getattr(client, "basic_groups", {}).get(int(ctype.get("basic_group_id", 0)), {}) or {}
            st_type = str((bg_info.get("status") or {}).get("@type", ""))
            can_edit_group = st_type in ("chatMemberStatusCreator", "chatMemberStatusAdministrator")

        self._edit_btn.Show(is_group and can_edit_group)
        self._edit_btn.SetName(
            "Edit channel settings and invite links" if is_channel else "Edit group settings and invite links"
        )
        self._edit_btn.Bind(wx.EVT_BUTTON, self._on_edit_group)
        self._more_btn.Bind(wx.EVT_BUTTON, self._on_more_options)
        self._copy_info_btn.Bind(wx.EVT_BUTTON, lambda _e: self._copy_selected_info())

        # Tab 2: Members (unlimited lazy DataViewCtrl for Groups / Supergroups; hidden for channel non-admins)
        self._members_list: _LazyListCtrl | None = None
        self._supergroup_id: int | None = None
        if ctype_name == "chatTypeSupergroup":
            self._supergroup_id = int(ctype["supergroup_id"])
        show_members_tab = is_group and (not is_channel or can_edit_group)
        if show_members_tab:
            members_panel = wx.Panel(notebook)
            m_sizer = wx.BoxSizer(wx.VERTICAL)
            members_noun = "Subscribers" if is_channel else "Members"
            self._members_list = _LazyListCtrl(members_panel, members_noun)
            self._members_list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, lambda _e: self._open_member_info())
            self._members_list.Bind(wx.EVT_CONTEXT_MENU, self._on_member_context_menu)
            self._members_list.Bind(wx.EVT_KEY_DOWN, self._on_member_key)
            m_sizer.Add(self._members_list, 1, wx.ALL | wx.EXPAND, 8)
            members_panel.SetSizer(m_sizer)
            self._members_tab_idx = notebook.GetPageCount()
            notebook.AddPage(members_panel, members_noun)
            if self._supergroup_id is not None:
                self._members_list.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_member_select)

        # Tabs 3–7: Photos, Files, Music, Voice & Video, Links (Unigram order, lazy + searchable)
        for tab_title, f_type in (
            ("Photos", "searchMessagesFilterPhoto"),
            ("Files", "searchMessagesFilterDocument"),
            ("Music", "searchMessagesFilterAudio"),
            ("Voice & Video", "searchMessagesFilterVoiceAndVideoNote"),
            ("Links", "searchMessagesFilterUrl"),
        ):
            tab = _MediaTabPanel(
                notebook,
                tab_title,
                f_type,
                chat_id,
                bus,
                msg_svc,
                run_async,
                on_jump_to_message=self._jump_from_tab,
            )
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
        root.Add(header_panel, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 12)
        root.Add(notebook, 1, wx.ALL | wx.EXPAND, 8)
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        root.Add(close_btn, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
        self.SetSizer(root)

        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        self._mute_btn.Bind(wx.EVT_BUTTON, self._on_toggle_mute)
        self._block_btn.Bind(wx.EVT_BUTTON, self._on_block)

        self._block_btn.Show(self._user_id is not None and not is_saved_messages)
        self._populate_initial(chat)
        if self._user_id is not None:
            self._run_async(self._load_user_details(self._user_id))
        else:
            self._block_btn.Hide()
            if self._supergroup_id is not None:
                self._run_async(self._load_supergroup_info_and_members(self._supergroup_id))
            elif ctype_name == "chatTypeBasicGroup":
                self._run_async(self._load_basic_group_details(int(ctype["basic_group_id"])))

    def _cleanup_media_tabs(self) -> None:
        for tab in self._media_tabs:
            tab.cleanup()

    def _jump_from_tab(self, chat_id: int, message_id: int) -> None:
        self._cleanup_media_tabs()
        if self._on_jump_to_message is not None:
            self._on_jump_to_message(chat_id, message_id)
        self.EndModal(wx.ID_OK)

    def _on_close(self, event: wx.CloseEvent) -> None:
        self._cleanup_media_tabs()
        event.Skip()

    def Destroy(self) -> bool:  # noqa: N802
        self._cleanup_media_tabs()
        return super().Destroy()

    def _rebuild_info_rows(self) -> None:
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        ctype_name = ctype.get("@type", "")
        title = str(chat.get("title", "Unknown"))
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0
        self._mute_btn.SetLabel("Unmute Notifications" if muted else "Mute Notifications")

        rows: list[tuple[str, str]] = [("Name", title)]
        subtitle_parts: list[str] = []

        if ctype_name == "chatTypePrivate":
            user = self._client.users.get(self._user_id, {}) if self._user_id else {}
            is_bot = user.get("type", {}).get("@type") == "userTypeBot"
            rows.append(("Type", "Bot" if is_bot else "Private Chat"))
            if user:
                status = format_user_status(user.get("status"))
                rows.append(("Status", status))
                subtitle_parts.append(status)
                if uname := (user.get("usernames") or {}).get("editable_username"):
                    rows.append(("Username", f"@{uname}"))
                if phone := user.get("phone_number"):
                    rows.append(("Phone", f"+{phone}"))
            if self._info_description:
                rows.append(("Bio", self._info_description))
            if self._info_note:
                rows.append(("Note", self._info_note))
        elif ctype_name == "chatTypeSecret":
            rows.append(("Type", "Secret Chat (End-to-End Encrypted)"))
            subtitle_parts.append("End-to-End Encrypted")
        elif ctype_name == "chatTypeSupergroup":
            sg = getattr(self._client, "supergroups", {}).get(int(ctype.get("supergroup_id", 0)), {})
            is_channel = bool(sg.get("is_channel", False))
            rows.append(("Type", "Channel" if is_channel else "Supergroup"))
            count = self._info_member_count or int(sg.get("member_count", 0) or 0)
            if count:
                count_label = "Subscribers" if is_channel else "Members"
                rows.append((count_label, str(count)))
                subtitle_parts.append(f"{count} {count_label.lower()}")
            if not is_channel and (online := self._client.online_counts.get(self._chat_id)):
                rows.append(("Online", str(online)))
                subtitle_parts.append(f"{online} online")
            usernames = sg.get("usernames") or {}
            uname = usernames.get("editable_username") or (
                (usernames.get("active_usernames") or [""])[0]
            )
            if uname:
                rows.append(("Username", f"@{uname}"))
            if self._info_invite_link:
                rows.append(("Invite Link", self._info_invite_link))
            if self._info_description:
                rows.append(("Description", self._info_description))
        elif ctype_name == "chatTypeBasicGroup":
            bg = getattr(self._client, "basic_groups", {}).get(int(ctype.get("basic_group_id", 0)), {})
            rows.append(("Type", "Basic Group"))
            count = self._info_member_count or int(bg.get("member_count", 0) or 0)
            if count:
                rows.append(("Members", str(count)))
                subtitle_parts.append(f"{count} members")
            if online := self._client.online_counts.get(self._chat_id):
                rows.append(("Online", str(online)))
                subtitle_parts.append(f"{online} online")
            if self._info_invite_link:
                rows.append(("Invite Link", self._info_invite_link))
            if self._info_description:
                rows.append(("Description", self._info_description))
        else:
            if online := self._client.online_counts.get(self._chat_id):
                rows.append(("Online", str(online)))
                subtitle_parts.append(f"{online} online")

        rows.append(("Notifications", "Muted" if muted else "Enabled"))

        self._header_title.SetLabel(title)
        self._header_subtitle.SetLabel(", ".join(subtitle_parts))
        prev_idx = self._info_list.selected_index()
        self._info_rows = rows
        self._info_list.model.set_labels([f"{k}: {v}" for k, v in rows])
        if rows:
            target = prev_idx if 0 <= prev_idx < len(rows) else 0
            self._info_list.Select(self._info_list.model.GetItem(target))
        self._copy_info_btn.Enable(bool(rows))
        if self._members_tab_idx is not None:
            chat = self._client.chats.get(self._chat_id, {})
            ctype = chat.get("type") or {}
            is_channel = False
            count = self._info_member_count
            if ctype.get("@type") == "chatTypeSupergroup":
                sg = getattr(self._client, "supergroups", {}).get(int(ctype.get("supergroup_id", 0)), {})
                is_channel = bool(sg.get("is_channel", False))
                count = count or int(sg.get("member_count", 0) or 0)
            elif ctype.get("@type") == "chatTypeBasicGroup":
                bg = getattr(self._client, "basic_groups", {}).get(int(ctype.get("basic_group_id", 0)), {})
                count = count or int(bg.get("member_count", 0) or 0)
            if count:
                tab_noun = "Subscribers" if is_channel else "Members"
                self._notebook.SetPageText(self._members_tab_idx, f"{tab_noun} ({count})")

    def _on_info_select(self, event: dv.DataViewEvent) -> None:
        idx = self._info_list.selected_index()
        self._copy_info_btn.Enable(0 <= idx < len(self._info_rows))
        event.Skip()

    def _on_info_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) or (
            event.ControlDown() and code == ord("C")
        ):
            self._copy_selected_info()
            return
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_info_context_menu, None)
            return
        event.Skip()

    def _on_info_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        if not self or self.IsBeingDeleted():
            return
        idx = self._info_list.selected_index()
        if not (0 <= idx < len(self._info_rows)):
            return
        key, value = self._info_rows[idx]
        menu = wx.Menu()
        if key == "Invite Link":
            m_val = menu.Append(wx.ID_ANY, "&Copy Invite Link")
            menu.Bind(wx.EVT_MENU, lambda _e: self._copy_text(value, "Invite Link"), m_val)
        elif key == "Username":
            m_val = menu.Append(wx.ID_ANY, "&Copy")
            menu.Bind(wx.EVT_MENU, lambda _e: self._copy_text(value, "Username"), m_val)
        else:
            m_val = menu.Append(wx.ID_ANY, f"&Copy {key}\tEnter")
            m_line = menu.Append(wx.ID_ANY, "Copy &Line")
            menu.Bind(wx.EVT_MENU, lambda _e: self._copy_text(value, key), m_val)
            menu.Bind(wx.EVT_MENU, lambda _e: self._copy_text(f"{key}: {value}", key), m_line)
        popup_menu_at(self._info_list, menu)

    def _copy_selected_info(self) -> None:
        idx = self._info_list.selected_index()
        if 0 <= idx < len(self._info_rows):
            key, value = self._info_rows[idx]
            self._copy_text(value, key)

    def _copy_text(self, text: str, label: str) -> None:
        if not text:
            return
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            self._bus.publish_soon(SpeechAnnounceRequested(f"Copied {label}", True))

    def _populate_initial(self, _chat: dict[str, Any]) -> None:
        self._rebuild_info_rows()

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
            bio = (full.get("bio") or {}).get("text", "")
            note = (full.get("note") or {}).get("text", "")
            is_blocked = bool(
                full.get("block_list") is not None
                or full.get("is_blocked", False)
            )
            wx.CallAfter(self._apply_user_loaded, bio, all_common, is_blocked, note)
        except Exception as exc:
            wx.CallAfter(self._show_details_error, f"Profile details unavailable: {plain(exc)}", ("user", user_id))

    def _show_details_error(self, message: str, target: tuple[str, int]) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._details_retry_target = target
        if hasattr(self, "_details_status") and self._details_status is not None:
            self._details_status.SetLabel(message)
        if hasattr(self, "_details_retry_btn") and self._details_retry_btn is not None:
            self._details_retry_btn.Show()
        self.Layout()
        self._bus.publish_soon(SpeechAnnounceRequested(message, False))

    def _clear_details_error(self) -> None:
        if not self or self.IsBeingDeleted():
            return
        if hasattr(self, "_details_status") and self._details_status is not None:
            self._details_status.SetLabel("")
        if hasattr(self, "_details_retry_btn") and self._details_retry_btn is not None:
            self._details_retry_btn.Hide()
        self.Layout()

    def _on_retry_details(self, _event: wx.CommandEvent) -> None:
        target = getattr(self, "_details_retry_target", None)
        if not target:
            return
        self._clear_details_error()
        kind, tid = target
        if kind == "user":
            self._run_async(self._load_user_details(tid))
        elif kind == "supergroup":
            self._run_async(self._load_supergroup_info_and_members(tid))
        elif kind == "basic_group":
            self._run_async(self._load_basic_group_details(tid))

    def _apply_user_loaded(
        self,
        bio: str,
        common_groups: list[dict[str, Any]],
        is_blocked: bool = False,
        note: str = "",
    ) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._is_blocked = is_blocked
        self._block_btn.SetLabel("Unblock User" if is_blocked else "Block User")
        changed = False
        if bio:
            self._info_description = bio
            changed = True
        if note != self._info_note:
            self._info_note = note
            changed = True
        if changed:
            self._rebuild_info_rows()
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
        except Exception as exc:
            wx.CallAfter(self._show_details_error, f"Group details unavailable: {plain(exc)}", ("supergroup", sg_id))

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
            labels, uids, statuses = self._format_members(members)
            wx.CallAfter(self._append_members, labels, uids, statuses)
        finally:
            self._members_loading = False

    async def _load_basic_group_details(self, bg_id: int) -> None:
        try:
            full = await self._chat_svc.get_basic_group_full_info(bg_id)
            wx.CallAfter(self._apply_group_info, full)
            labels, uids, statuses = self._format_members(full.get("members", []))
            wx.CallAfter(self._append_members, labels, uids, statuses)
        except Exception as exc:
            wx.CallAfter(self._show_details_error, f"Group details unavailable: {plain(exc)}", ("basic_group", bg_id))

    def _apply_group_info(self, full: dict[str, Any]) -> None:
        if not self or self.IsBeingDeleted():
            return
        changed = False
        if desc := full.get("description"):
            self._info_description = str(desc)
            changed = True
        if count := int(full.get("member_count", 0) or 0):
            self._info_member_count = count
            changed = True
        invite = (full.get("invite_link") or {}).get("invite_link")
        if invite:
            self._info_invite_link = str(invite)
            changed = True
        if changed:
            self._rebuild_info_rows()

    def _format_members(
        self, members: list[dict[str, Any]]
    ) -> tuple[list[str], list[int], list[dict[str, Any]]]:
        labels: list[str] = []
        uids: list[int] = []
        statuses: list[dict[str, Any]] = []
        role_map = {
            "chatMemberStatusCreator": "Owner",
            "chatMemberStatusAdministrator": "Admin",
            "chatMemberStatusRestricted": "Restricted",
            "chatMemberStatusBanned": "Banned",
        }
        for m in members:
            mid = m.get("member_id", {})
            if mid.get("@type") == "messageSenderUser":
                uid = int(mid["user_id"])
                user = self._client.users.get(uid, {})
                first = str(user.get("first_name", "") or "").strip()
                last = str(user.get("last_name", "") or "").strip()
                name = " ".join(p for p in (first, last) if p).strip() or f"User {uid}"
                status = format_user_status(user.get("status"))
                st = m.get("status") or {}
                role = role_map.get(st.get("@type", ""), "")
                label = f"{name} ({role}) — {status}" if role else f"{name} — {status}"
                labels.append(label)
                uids.append(uid)
                statuses.append(st)
        return labels, uids, statuses

    def _append_members(
        self,
        labels: list[str],
        uids: list[int] | None = None,
        statuses: list[dict[str, Any]] | None = None,
    ) -> None:
        if not self or self.IsBeingDeleted():
            return
        if self._members_list is not None and labels:
            self._members_list.model.append_labels(labels)
            if uids:
                self._member_uids.extend(uids)
            if statuses:
                self._member_statuses.extend(statuses)

    def _selected_member_uid(self) -> int | None:
        if self._members_list is None:
            return None
        idx = self._members_list.selected_index()
        if 0 <= idx < len(self._member_uids):
            return self._member_uids[idx]
        return None

    def _on_member_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_member_context_menu, None)
            return
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._open_member_info()
            return
        event.Skip()

    def _my_admin_rights(self) -> tuple[bool, bool, bool]:
        """Return (is_owner, can_restrict, can_promote) for the current user in this chat."""
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        tname = ctype.get("@type", "")
        st: dict[str, Any] = {}
        if tname == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
            st = sg.get("status", {})
        elif tname == "chatTypeBasicGroup":
            bg = self._client.basic_groups.get(int(ctype.get("basic_group_id", 0)), {})
            st = bg.get("status", {})
        stype = st.get("@type", "")
        if stype == "chatMemberStatusCreator":
            return True, True, True
        if stype == "chatMemberStatusAdministrator":
            rights = st.get("rights") or {}
            return False, bool(rights.get("can_restrict_members", False)), bool(rights.get("can_promote_members", False))
        return False, False, False

    def _on_member_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        uid = self._selected_member_uid()
        if uid is None or self._members_list is None:
            return
        idx = self._members_list.selected_index()
        target_st = self._member_statuses[idx] if 0 <= idx < len(self._member_statuses) else {}
        target_type = target_st.get("@type", "")
        my_id = getattr(self._client, "my_user_id", 0)
        is_owner, can_restrict, can_promote = self._my_admin_rights()
        modifiable = uid != my_id and target_type != "chatMemberStatusCreator"

        menu = wx.Menu()
        m_info = menu.Append(wx.ID_ANY, "&View Info\tEnter")
        m_chat = menu.Append(wx.ID_ANY, "&Chat")
        menu.Bind(wx.EVT_MENU, lambda _e: self._open_member_info(), m_info)
        menu.Bind(wx.EVT_MENU, lambda _e: self._open_member_chat(uid), m_chat)

        if modifiable and can_promote and (is_owner or target_type != "chatMemberStatusAdministrator"):
            menu.AppendSeparator()
            if target_type == "chatMemberStatusAdministrator":
                m_demote = menu.Append(wx.ID_ANY, "&Demote to Member")
                menu.Bind(
                    wx.EVT_MENU,
                    lambda _e: self._set_member_status(uid, {"@type": "chatMemberStatusMember", "member_until_date": 0}),
                    m_demote,
                )
            else:
                m_promote = menu.Append(wx.ID_ANY, "&Promote to Admin")
                admin_rights = {
                    "@type": "chatAdministratorRights",
                    "can_manage_chat": True,
                    "can_change_info": False,
                    "can_post_messages": True,
                    "can_edit_messages": False,
                    "can_delete_messages": True,
                    "can_invite_users": True,
                    "can_restrict_members": True,
                    "can_pin_messages": True,
                    "can_manage_topics": False,
                    "can_promote_members": False,
                    "can_manage_video_chats": True,
                    "is_anonymous": False,
                }
                menu.Bind(
                    wx.EVT_MENU,
                    lambda _e, r=admin_rights: self._set_member_status(
                        uid, {"@type": "chatMemberStatusAdministrator", "can_be_edited": True, "rights": r}
                    ),
                    m_promote,
                )

        if modifiable and can_restrict:
            m_kick = menu.Append(wx.ID_ANY, "&Kick from Group")
            m_ban = menu.Append(wx.ID_ANY, "&Ban from Group")
            menu.Bind(
                wx.EVT_MENU,
                lambda _e: self._set_member_status(uid, {"@type": "chatMemberStatusLeft"}),
                m_kick,
            )
            menu.Bind(
                wx.EVT_MENU,
                lambda _e: self._set_member_status(uid, {"@type": "chatMemberStatusBanned", "banned_until_date": 0}),
                m_ban,
            )

        popup_menu_at(self._members_list, menu)

    def _set_member_status(self, uid: int, status: dict[str, Any]) -> None:
        async def _apply() -> None:
            try:
                await self._chat_svc.set_chat_member_status(self._chat_id, uid, status)
                wx.CallAfter(self._apply_member_status_local, uid, status)
                await self._bus.publish(SpeechAnnounceRequested("Member updated", True))
            except Exception as exc:
                await self._bus.publish(SpeechAnnounceRequested(f"Action failed. {plain(exc)}", True))

        self._run_async(_apply())

    def _apply_member_status_local(self, uid: int, status: dict[str, Any]) -> None:
        if not self or self.IsBeingDeleted() or self._members_list is None:
            return
        if uid not in self._member_uids:
            return
        idx = self._member_uids.index(uid)
        stype = str(status.get("@type", ""))
        if stype in ("chatMemberStatusLeft", "chatMemberStatusBanned"):
            self._member_uids.pop(idx)
            if idx < len(self._member_statuses):
                self._member_statuses.pop(idx)
            if idx < len(self._members_list.model.labels):
                self._members_list.model.labels.pop(idx)
                self._members_list.model.Reset(len(self._members_list.model.labels))
            return
        role_map = {
            "chatMemberStatusCreator": "Owner",
            "chatMemberStatusAdministrator": "Admin",
            "chatMemberStatusRestricted": "Restricted",
            "chatMemberStatusBanned": "Banned",
        }
        if idx < len(self._member_statuses):
            self._member_statuses[idx] = status
        user = self._client.users.get(uid, {})
        first = str(user.get("first_name", "") or "").strip()
        last = str(user.get("last_name", "") or "").strip()
        name = " ".join(p for p in (first, last) if p).strip() or f"User {uid}"
        u_status = format_user_status(user.get("status"))
        role = role_map.get(stype, "")
        label = f"{name} ({role}) — {u_status}" if role else f"{name} — {u_status}"
        if idx < len(self._members_list.model.labels):
            self._members_list.model.labels[idx] = label
            self._members_list.model.RowChanged(idx)

    def _open_member_info(self) -> None:
        uid = self._selected_member_uid()
        if uid is None:
            return

        async def _open() -> None:
            chat = await self._chat_svc.open_or_create_private_chat(uid)
            cid = int(chat.get("id", 0))
            if cid:
                wx.CallAfter(self._show_member_profile, cid)

        self._run_async(_open())

    def _show_member_profile(self, chat_id: int) -> None:
        if not self or self.IsBeingDeleted():
            return
        dlg = ProfileDialog(
            self,
            chat_id,
            self._bus,
            self._client,
            self._chat_svc,
            self._msg_svc,
            self._secret_svc,
            self._run_async,
            on_open_chat=self._on_open_chat,
            on_jump_to_message=self._on_jump_to_message,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _open_member_chat(self, uid: int) -> None:
        if self._on_open_chat is None:
            return

        async def _open() -> None:
            chat = await self._chat_svc.open_or_create_private_chat(uid)
            cid = int(chat.get("id", 0))
            if cid:
                wx.CallAfter(self._jump_and_close, cid)

        self._run_async(_open())

    def _jump_and_close(self, chat_id: int) -> None:
        if self._on_open_chat is not None:
            self._on_open_chat(chat_id)
        if self:
            self.EndModal(wx.ID_OK)

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self.EndModal(wx.ID_CANCEL)
            return
        event.Skip()

    def _on_open_this_chat(self, _event: wx.CommandEvent) -> None:
        if self._on_open_chat is not None:
            self._on_open_chat(self._chat_id)
            self.EndModal(wx.ID_OK)

    def _on_groups_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_groups_context_menu, None)
            return
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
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

    def _on_groups_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        if self._groups_list is None:
            return
        idx = self._groups_list.selected_index()
        if not (0 <= idx < len(self._common_groups)):
            return
        grp = self._common_groups[idx]
        gid = int(grp["id"])
        muted = int((grp.get("notification_settings") or {}).get("mute_for", 0) or 0) > 0
        menu = wx.Menu()
        m_open = menu.Append(wx.ID_ANY, "&Open Group\tEnter")
        m_mute = menu.Append(wx.ID_ANY, "&Unmute Group" if muted else "&Mute Forever")
        m_arch = menu.Append(wx.ID_ANY, "&Archive Group")
        menu.Bind(wx.EVT_MENU, self._on_open_selected_group, m_open)
        menu.Bind(
            wx.EVT_MENU,
            lambda _e: self._run_async(
                self._chat_svc.set_chat_notification_settings(gid, 0 if muted else 2147483647)
            ),
            m_mute,
        )
        menu.Bind(
            wx.EVT_MENU,
            lambda _e: self._run_async(self._chat_svc.move_chat_to_archive(gid, True)),
            m_arch,
        )
        popup_menu_at(self._groups_list, menu)

    def _on_edit_group(self, _event: wx.CommandEvent) -> None:
        dlg = GroupManageDialog(
            self,
            self._chat_id,
            self._client,
            self._chat_svc,
            self._run_async,
            on_left_chat=lambda: wx.CallAfter(
                lambda: self.EndModal(wx.ID_CANCEL) if self and not self.IsBeingDeleted() else None
            ),
            on_updated=self._refresh_after_edit,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _refresh_after_edit(self) -> None:
        if not self:
            return
        self._rebuild_info_rows()
        if self._supergroup_id is not None:
            self._run_async(self._reload_group_info(supergroup_id=self._supergroup_id))
        else:
            chat = self._client.chats.get(self._chat_id, {})
            ctype = chat.get("type") or {}
            if ctype.get("@type") == "chatTypeBasicGroup":
                self._run_async(
                    self._reload_group_info(basic_group_id=int(ctype.get("basic_group_id", 0)))
                )

    async def _reload_group_info(
        self, *, supergroup_id: int = 0, basic_group_id: int = 0
    ) -> None:
        try:
            if supergroup_id:
                full = await self._chat_svc.get_supergroup_full_info(supergroup_id)
            elif basic_group_id:
                full = await self._chat_svc.get_basic_group_full_info(basic_group_id)
            else:
                return
            wx.CallAfter(self._apply_group_info, full)
        except Exception:
            pass

    def _on_toggle_mute(self, _event: wx.CommandEvent) -> None:
        self._run_async(self._toggle_mute_async())

    async def _toggle_mute_async(self) -> None:
        chat_id = self._chat_id
        chat = self._client.chats.get(chat_id, {})
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0
        await self._chat_svc.set_chat_notification_settings(chat_id, 0 if muted else 2147483647)
        wx.CallAfter(self._after_mute_toggle)

    def _on_more_options(self, _event: wx.CommandEvent) -> None:
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type") or {}
        ctype_name = str(ctype.get("@type", ""))
        is_group = ctype_name in ("chatTypeBasicGroup", "chatTypeSupergroup")
        is_channel = False
        is_public_sg = False
        if ctype_name == "chatTypeSupergroup":
            sg = getattr(self._client, "supergroups", {}).get(int(ctype.get("supergroup_id", 0)), {}) or {}
            is_channel = bool(sg.get("is_channel", False))
            usernames = sg.get("usernames") or {}
            is_public_sg = bool(
                usernames.get("editable_username") or (usernames.get("active_usernames") or [])
            )
        menu = wx.Menu()
        if self._user_id is not None and ctype_name == "chatTypePrivate":
            my_id = int(getattr(self._client, "my_user_id", 0) or 0)
            target_user = self._client.users.get(self._user_id, {}) or {}
            is_bot = (target_user.get("type") or {}).get("@type") == "userTypeBot"
            if not is_bot and self._user_id != my_id:
                m_secret = menu.Append(wx.ID_ANY, "Start &Secret Chat")
                menu.Bind(wx.EVT_MENU, self._on_start_secret, m_secret)
            if self._user_id != my_id:
                m_note = menu.Append(wx.ID_ANY, "Set &Note...")
                menu.Bind(wx.EVT_MENU, self._on_set_user_note, m_note)
                m_block = menu.Append(
                    wx.ID_ANY, "&Unblock User" if self._is_blocked else "&Block User"
                )
                menu.Bind(wx.EVT_MENU, self._on_block, m_block)
        if not is_channel and not is_public_sg:
            m_clear = menu.Append(wx.ID_ANY, "&Clear Chat History...")
            menu.Bind(wx.EVT_MENU, self._on_clear_history, m_clear)
        if is_group:
            m_leave = menu.Append(
                wx.ID_ANY, "&Leave Channel..." if is_channel else "&Leave Group..."
            )
            menu.Bind(wx.EVT_MENU, self._on_leave_chat, m_leave)
        if menu.GetMenuItemCount() == 0:
            menu.Destroy()
            return
        popup_menu_at(self._more_btn, menu, from_button=True)

    def _on_set_user_note(self, _event: wx.CommandEvent) -> None:
        if self._user_id is None:
            return
        dlg = wx.TextEntryDialog(
            self,
            "Personal note for this contact (leave blank to clear):",
            "Set Contact Note",
            self._info_note,
        )
        if dlg.ShowModal() == wx.ID_OK:
            new_note = dlg.GetValue().strip()
            self._run_async(self._save_user_note_async(self._user_id, new_note))
        dlg.Destroy()

    async def _save_user_note_async(self, user_id: int, note: str) -> None:
        try:
            await self._chat_svc.set_user_note(user_id, note)
            wx.CallAfter(self._after_user_note_saved, note)
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not save note. {plain(exc)}", True)
            )

    def _after_user_note_saved(self, note: str) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._info_note = note
        self._rebuild_info_rows()
        self._bus.publish_soon(
            SpeechAnnounceRequested("Note updated" if note else "Note cleared", True)
        )

    def _on_clear_history(self, _event: wx.CommandEvent) -> None:
        if (
            wx.MessageBox(
                "Clear all chat history?",
                "Clear History",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._clear_history_async())

    async def _clear_history_async(self) -> None:
        try:
            await self._chat_svc.delete_chat_history(self._chat_id, remove_from_chat_list=False)
            await self._bus.publish(SpeechAnnounceRequested("Chat history cleared", True))
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not clear history. {plain(exc)}", True)
            )

    def _on_leave_chat(self, _event: wx.CommandEvent) -> None:
        if (
            wx.MessageBox(
                "Leave this group or channel?",
                "Leave Chat",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._leave_chat_async())

    async def _leave_chat_async(self) -> None:
        try:
            await self._chat_svc.leave_chat(self._chat_id)
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not leave chat. {plain(exc)}", True)
            )
            return
        wx.CallAfter(lambda: self.EndModal(wx.ID_CANCEL) if self and not self.IsBeingDeleted() else None)

    def _after_mute_toggle(self) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._rebuild_info_rows()
        self._bus.publish_soon(SpeechAnnounceRequested(self._mute_btn.GetLabel().replace(" Notifications", ""), True))

    def _on_start_secret(self, _event: wx.CommandEvent) -> None:
        if self._user_id is None:
            return

        async def _start() -> None:
            chat = await self._secret_svc.create_secret_chat(self._user_id)
            cid = int(chat.get("id", 0)) if isinstance(chat, dict) else 0
            if cid and self._on_open_chat is not None:
                wx.CallAfter(self._jump_and_close, cid)

        self._run_async(_start())
        if self._on_open_chat is None:
            self.EndModal(wx.ID_CANCEL)

    def _on_block(self, _event: wx.CommandEvent) -> None:
        if self._user_id is None:
            return
        blocking = not self._is_blocked
        prompt = "Block this user?" if blocking else "Unblock this user?"
        title = "Block User" if blocking else "Unblock User"
        if (
            wx.MessageBox(
                prompt,
                title,
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                self,
            )
            != wx.YES
        ):
            return
        self._run_async(self._toggle_block_async(self._user_id, blocking))

    async def _toggle_block_async(self, user_id: int, blocking: bool) -> None:
        try:
            await self._chat_svc.block_user(user_id, block=blocking)
            wx.CallAfter(self._after_block_toggle, blocking)
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not update block status. {plain(exc)}", True)
            )

    def _after_block_toggle(self, blocking: bool) -> None:
        if not self or self.IsBeingDeleted():
            return
        self._is_blocked = blocking
        self._block_btn.SetLabel("Unblock User" if blocking else "Block User")
        self._bus.publish_soon(
            SpeechAnnounceRequested("User blocked" if blocking else "User unblocked", True)
        )
