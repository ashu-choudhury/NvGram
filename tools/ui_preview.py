#!/usr/bin/env python3
"""Offline UI/UX preview launcher for NVGram windows and call interfaces."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

if sys.platform == "linux":
    from importlib.util import find_spec

    if find_spec("wx") is None:
        from nvgram import _attach_system_wx

        _attach_system_wx()

import wx

from nvgram.a11y.speech import SpeechService
from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    AuthStage,
    CallStateChanged,
    GroupCallParticipantsUpdated,
)
from nvgram.media.call_service import CallSession, GroupCallSession
from nvgram.services.settings_service import AppPreferences
from nvgram.ui.call_dialog import AddPeopleToCallDialog, CallDialog
from nvgram.ui.call_tools import CallAudioDialog
from nvgram.ui.group_call_dialog import GroupCallDialog
from nvgram.ui.login_frame import LoginFrame
from nvgram.ui.main_frame import MainFrame
from nvgram.ui.shortcut_help import ShortcutHelp


class _PreviewClient:
    def __init__(self) -> None:
        self.connection_state = "connectionStateReady"
        self.my_user_id = 1
        self.users: dict[int, dict[str, Any]] = {
            1: {"id": 1, "first_name": "You", "last_name": "", "usernames": {"active_usernames": ["you"]}},
            2: {
                "id": 2,
                "first_name": "Aarav",
                "last_name": "Mehta",
                "status": {"@type": "userStatusOnline", "expires": 9999999999},
                "usernames": {"active_usernames": ["aarav"]},
            },
            3: {
                "id": 3,
                "first_name": "Priya",
                "last_name": "Sharma",
                "status": {"@type": "userStatusRecently"},
                "usernames": {"active_usernames": ["priya"]},
            },
        }
        self.supergroups: dict[int, dict[str, Any]] = {
            10: {
                "id": 10,
                "is_channel": False,
                "is_forum": False,
                "member_count": 18,
                "status": {"@type": "chatMemberStatusMember"},
            },
            20: {
                "id": 20,
                "is_channel": True,
                "is_forum": False,
                "member_count": 1240,
                "status": {"@type": "chatMemberStatusMember"},
            },
        }
        self.basic_groups: dict[int, dict[str, Any]] = {}
        self.secret_chats: dict[int, dict[str, Any]] = {}
        self.online_counts: dict[int, int] = {1002: 5}
        self.folders: list[dict[str, Any]] = []
        self.chat_folders: list[dict[str, Any]] = []
        self.folder_chat_ids: dict[int, list[int]] = {}
        self.main_chat_ids: list[int] = [1001, 1002, 1003]
        self.archive_chat_ids: list[int] = []
        self.chats: dict[int, dict[str, Any]] = {
            1001: {
                "id": 1001,
                "title": "Aarav Mehta",
                "type": {"@type": "chatTypePrivate", "user_id": 2},
                "unread_count": 0,
                "last_message": {
                    "id": 102,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 2},
                    "content": {"@type": "messageText", "text": {"text": "Ready for the call UI review?"}},
                },
            },
            1002: {
                "id": 1002,
                "title": "NVGram Design Team",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 10},
                "unread_count": 2,
                "last_message": {
                    "id": 202,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 3},
                    "content": {"@type": "messageText", "text": {"text": "Let's test the voice chat layout."}},
                },
            },
            1003: {
                "id": 1003,
                "title": "NVGram Announcements",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 20},
                "unread_count": 0,
                "permissions": {"can_send_basic_messages": False},
                "last_message": {
                    "id": 302,
                    "sender_id": {"@type": "messageSenderChat", "chat_id": 1003},
                    "content": {"@type": "messageText", "text": {"text": "Preview release notes"}},
                },
            },
        }

    def get_archive_count(self) -> int:
        return 0

    def unread_by_folder(self) -> dict[int, int]:
        return {}

    def get_sorted_chats(self, _list_type: str = "chatListMain", _folder_id: int = 0) -> list[dict[str, Any]]:
        return [self.chats[cid] for cid in self.main_chat_ids]

    def get_unread_chats(self) -> list[dict[str, Any]]:
        return [c for c in self.get_sorted_chats() if c.get("unread_count", 0) > 0]


class _PreviewCalls:
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self.calls: dict[int, CallSession] = {}
        self.group_calls: dict[int, GroupCallSession] = {}
        self.active_call_id: int | None = None
        self.selected_devices = ("default", "default")
        self.noise_levels = (2, 1)

    def list_audio_devices(self):
        mics = [("Default Microphone", "default"), ("USB Headset Mic", "usb-mic")]
        spks = [("Default Speakers", "default"), ("USB Headset", "usb-spk")]
        return mics, spks

    def set_audio_devices(self, mic_key: Any, spk_key: Any) -> None:
        self.selected_devices = (mic_key, spk_key)

    def set_noise_levels(self, mic: int, speaker: int) -> None:
        self.noise_levels = (mic, speaker)

    def diagnostics(self) -> str:
        return "Preview diagnostics\nMic peak: -14.2 dBFS (0 drops)\nSpeaker peak: -18.5 dBFS (0 drops)"

    def seed_call(self, call_id: int, state: str) -> None:
        is_outgoing = state == "outgoing"
        td_state = {
            "ringing": "callStatePending",
            "outgoing": "callStatePending",
            "connected": "callStateReady",
            "hold": "callStateReady",
            "ended": "callStateDiscarded",
        }.get(state, "callStateReady")
        sess = CallSession(
            call_id=call_id,
            user_id=2,
            is_outgoing=is_outgoing,
            is_video=False,
            state=td_state,
            emojis=("🔑", "🚀", "🎧", "🌟") if td_state == "callStateReady" else (),
            is_held=(state == "hold"),
            connected_at=(time.monotonic() - 83) if td_state == "callStateReady" else None,
        )
        if td_state == "callStateReady":
            sess.webrtc_state = "CONNECTED"
        self.calls[call_id] = sess
        self.active_call_id = call_id

    def seed_group_call(self, gc_id: int) -> None:
        sess = GroupCallSession(group_call_id=gc_id, chat_id=1002, is_muted=False)
        sess.participants = {
            1: {"participant_id": {"@type": "messageSenderUser", "user_id": 1}, "order": 3, "is_muted_for_all_users": False, "is_speaking": False},
            2: {"participant_id": {"@type": "messageSenderUser", "user_id": 2}, "order": 2, "is_muted_for_all_users": False, "is_speaking": True},
            3: {"participant_id": {"@type": "messageSenderUser", "user_id": 3}, "order": 1, "is_muted_for_all_users": True, "is_hand_raised": True},
        }
        self.group_calls[gc_id] = sess

    async def accept_call(self, call_id: int) -> None:
        sess = self.calls.get(call_id)
        if sess:
            sess.state = "callStateReady"
            sess.emojis = ("🔑", "🚀", "🎧", "🌟")
            sess.connected_at = time.monotonic()
            await self._bus.publish(CallStateChanged(call_id, 2, "callStateReady", False, sess.is_outgoing, sess.emojis))

    def set_muted(self, call_id: int, muted: bool) -> None:
        sess = self.calls.get(call_id)
        if sess:
            sess.is_muted = muted

    async def hold_call(self, call_id: int) -> None:
        sess = self.calls.get(call_id)
        if sess:
            sess.is_held = True

    async def switch_call(self, call_id: int) -> None:
        sess = self.calls.get(call_id)
        if sess:
            sess.is_held = False

    async def hang_up(self, call_id: int) -> None:
        await self.discard_call(call_id)

    async def invite_voice_chat(self, group_call_id: int, user_id: int) -> None:
        sess = self.group_calls.get(group_call_id)
        if sess is not None:
            sess.participants[user_id] = {
                "participant_id": {"@type": "messageSenderUser", "user_id": user_id},
                "order": 1,
                "is_muted_for_all_users": False,
                "is_speaking": False,
            }
            await self._bus.publish(GroupCallParticipantsUpdated(group_call_id))

    async def get_group_call_invite_link(self, group_call_id: int) -> str:
        if group_call_id not in self.group_calls:
            raise ValueError("Voice chat has ended")
        return f"https://t.me/nvgram_design?videochat=preview-{group_call_id}"

    async def migrate_call_to_group(
        self, call_id: int, invite_user_ids: int | list[int], title: str = "Group Call"
    ) -> tuple[int, int]:
        targets = [invite_user_ids] if isinstance(invite_user_ids, int) else list(invite_user_ids)
        gc_id = 8001
        self.seed_group_call(gc_id)
        for uid in targets:
            self.group_calls[gc_id].participants[uid] = {
                "participant_id": {"@type": "messageSenderUser", "user_id": uid},
                "order": 1,
                "is_muted_for_all_users": False,
                "is_speaking": False,
            }
        await self.hang_up(call_id)
        return 1002, gc_id

    async def discard_call(self, call_id: int) -> None:
        sess = self.calls.get(call_id)
        if sess:
            sess.state = "callStateDiscarded"
            await self._bus.publish(CallStateChanged(call_id, 2, "callStateDiscarded", False, sess.is_outgoing))

    async def toggle_group_mute(self, gc_id: int) -> bool:
        sess = self.group_calls.get(gc_id)
        if not sess:
            return False
        sess.is_muted = not sess.is_muted
        await self._bus.publish(GroupCallParticipantsUpdated(gc_id))
        return sess.is_muted

    async def raise_hand(self, gc_id: int, raised: bool = True) -> None:
        sess = self.group_calls.get(gc_id)
        if sess is not None:
            sess.hand_raised = raised
            if 1 in sess.participants:
                sess.participants[1]["is_hand_raised"] = raised
        await self._bus.publish(GroupCallParticipantsUpdated(gc_id))

    async def load_participants(self, gc_id: int) -> None:
        await self._bus.publish(GroupCallParticipantsUpdated(gc_id))

    async def leave_group_call(self, gc_id: int) -> None:
        self.group_calls.pop(gc_id, None)

    async def end_group_call(self, gc_id: int) -> None:
        self.group_calls.pop(gc_id, None)

    async def set_participant_volume(self, gc_id: int, pid: dict[str, Any], vol: int) -> None:
        pass

    async def invite_to_group_call(self, gc_id: int, uids: list[int]) -> None:
        pass


class _PreviewChatSvc:
    async def load_chats(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def open_chat(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def close_chat(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def set_online(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def set_chat_draft(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def mark_all_as_read(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def get_user_full_info(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def get_supergroup_full_info(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    def can_start_or_join_call(self, chat_id: int) -> bool:
        return chat_id in (1001, 1002)


class _PreviewMsgSvc:
    def __init__(self) -> None:
        self._data: dict[int, list[dict[str, Any]]] = {
            1001: [
                {
                    "id": 101,
                    "chat_id": 1001,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 2},
                    "content": {"@type": "messageText", "text": {"text": "Hey! Testing the private chat UI."}},
                },
                {
                    "id": 102,
                    "chat_id": 1001,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 1},
                    "is_outgoing": True,
                    "reply_to": {"@type": "messageReplyToMessage", "chat_id": 1001, "message_id": 101},
                    "content": {"@type": "messageText", "text": {"text": "Looks great! Let's check the call dialog next."}},
                },
            ],
            1002: [
                {
                    "id": 201,
                    "chat_id": 1002,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 2},
                    "content": {"@type": "messageText", "text": {"text": "Group voice chat preview is ready."}},
                },
            ],
            1003: [
                {
                    "id": 301,
                    "chat_id": 1003,
                    "sender_id": {"@type": "messageSenderChat", "chat_id": 1003},
                    "content": {"@type": "messageText", "text": {"text": "First post in channel."}},
                },
                {
                    "id": 302,
                    "chat_id": 1003,
                    "sender_id": {"@type": "messageSenderChat", "chat_id": 1003},
                    "content": {
                        "@type": "messageText",
                        "text": {
                            "text": "Jump to https://t.me/nvgram/301 or https://t.me/design",
                            "entities": [
                                {"offset": 8, "length": 22, "type": {"@type": "textEntityTypeUrl"}},
                                {"offset": 34, "length": 19, "type": {"@type": "textEntityTypeUrl"}},
                            ],
                        },
                    },
                },
            ],
        }

    async def get_chat_history(self, chat_id: int, **_kw: Any) -> list[dict[str, Any]]:
        return list(reversed(self._data.get(chat_id, [])))

    async def get_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        for m in self._data.get(chat_id, []):
            if m["id"] == message_id:
                return m
        raise KeyError(message_id)


class _PreviewSettingsSvc:
    def __init__(self) -> None:
        self.prefs = AppPreferences(earcons_enabled=False, check_updates=False)

    def save_prefs(self) -> None:
        pass


class _PreviewAuthSvc:
    stage = AuthStage.WAIT_PHONE_NUMBER


class PreviewApp:
    def __init__(self) -> None:
        self.app = wx.App(False)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.bus = EventBus()
        self.bus.set_event_loop(self.loop)
        self.bus.set_ui_dispatcher(wx.CallAfter)
        self.speech = SpeechService(self.bus)
        self.client = _PreviewClient()
        self.calls = _PreviewCalls(self.bus)
        self.chat_svc = _PreviewChatSvc()
        self.msg_svc = _PreviewMsgSvc()
        self.settings_svc = _PreviewSettingsSvc()
        self.auth_svc = _PreviewAuthSvc()

    def run_async(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def launch_view(self, view: str, state: str = "connected") -> wx.Window:
        if view == "call":
            cid = 9001
            self.calls.seed_call(cid, state)

            def on_add(win: CallDialog) -> None:
                dlg_add = AddPeopleToCallDialog(win, self.client, excluded_ids={2})
                try:
                    if dlg_add.ShowModal() == wx.ID_OK and dlg_add.selected_user_ids:
                        ids = dlg_add.selected_user_ids

                        async def _migrate() -> None:
                            await self.calls.migrate_call_to_group(cid, ids)
                            wx.CallAfter(lambda: (win.Destroy(), self.launch_view("group-call")))

                        self.run_async(_migrate())
                finally:
                    dlg_add.Destroy()

            dlg = CallDialog(
                None,
                self.bus,
                self.calls,  # type: ignore[arg-type]
                self.client,  # type: ignore[arg-type]
                self.run_async,
                call_id=cid,
                on_add=on_add,
                on_audio=lambda _e=None: self.launch_view("call-audio"),
            )
            sess = self.calls.calls[cid]
            dlg._on_call_state(
                CallStateChanged(cid, 2, sess.state, False, sess.is_outgoing, sess.emojis)
            )
            dlg.Show()
            return dlg
        if view == "group-call":
            gc_id = 8001
            self.calls.seed_group_call(gc_id)
            dlg = GroupCallDialog(
                None,
                -9001,
                gc_id,
                self.bus,
                self.calls,  # type: ignore[arg-type]
                self.client,  # type: ignore[arg-type]
                self.run_async,
            )
            dlg.Show()
            return dlg
        if view == "add-people":
            dlg = AddPeopleToCallDialog(
                None,
                self.client,  # type: ignore[arg-type]
                excluded_ids={2},
                search_fn=lambda q: [(99, f"Global Match (@{q.lstrip('@')})")],
            )
            dlg.ShowModal()
            dlg.Destroy()
            return dlg
        if view == "call-audio":
            dlg = CallAudioDialog(None, self.calls, self.settings_svc, self.bus)
            dlg.ShowModal()
            dlg.Destroy()
            return dlg
        if view == "main":
            frame = MainFrame(
                self.bus,
                self.client,  # type: ignore[arg-type]
                self.auth_svc,  # type: ignore[arg-type]
                self.chat_svc,  # type: ignore[arg-type]
                self.msg_svc,  # type: ignore[arg-type]
                SimpleNamespace(),  # type: ignore[arg-type]
                self.settings_svc,  # type: ignore[arg-type]
                self.calls,  # type: ignore[arg-type]
                SimpleNamespace(play_earcon=lambda *_a, **_kw: None),  # type: ignore[arg-type]
                self.run_async,
            )
            frame.Show()
            return frame
        if view == "login":
            frame = LoginFrame(self.bus, self.auth_svc, self.run_async)  # type: ignore[arg-type]
            frame.Show()
            return frame
        if view == "shortcuts":
            dlg = ShortcutHelp(None)
            dlg.Show()
            return dlg
        raise ValueError(f"Unknown preview view: {view}")

    def show_launcher(self) -> None:
        frame = wx.Frame(None, title="NVGram UI Preview Launcher", size=(420, 360))
        panel = wx.Panel(frame)
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(wx.StaticText(panel, label="Choose a UI screen to preview (offline):"), 0, wx.ALL, 10)
        options = [
            ("Private Call — Incoming (Ringing)", ("call", "ringing")),
            ("Private Call — Connected", ("call", "connected")),
            ("Private Call — On Hold", ("call", "hold")),
            ("Add People to Call (Multi-Select)", ("add-people", "connected")),
            ("Group Voice Chat", ("group-call", "connected")),
            ("Call Audio & Diagnostics", ("call-audio", "connected")),
            ("Main Window (Chats + Channel)", ("main", "connected")),
            ("Login Wizard", ("login", "connected")),
            ("Keyboard Shortcuts Help", ("shortcuts", "connected")),
        ]
        listbox = wx.ListBox(panel, choices=[label for label, _ in options])
        listbox.SetName("Preview screens")
        listbox.SetSelection(0)
        root.Add(listbox, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)
        open_btn = wx.Button(panel, label="&Open Preview")
        root.Add(open_btn, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

        def on_open(_event: wx.Event) -> None:
            idx = listbox.GetSelection()
            if 0 <= idx < len(options):
                view, state = options[idx][1]
                self.launch_view(view, state)

        open_btn.Bind(wx.EVT_BUTTON, on_open)
        listbox.Bind(wx.EVT_LISTBOX_DCLICK, on_open)
        panel.SetSizer(root)
        frame.Centre()
        frame.Show()
        listbox.SetFocus()

    def run(self, view: str | None, state: str) -> int:
        if view:
            self.launch_view(view, state)
        else:
            self.show_launcher()
        self.app.MainLoop()
        self.speech.close()
        self.loop.call_soon_threadsafe(self.loop.stop)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NVGram offline UI/UX preview launcher")
    parser.add_argument(
        "--view",
        choices=["call", "add-people", "group-call", "call-audio", "main", "login", "shortcuts"],
        help="Directly launch a specific UI view instead of the chooser",
    )
    parser.add_argument(
        "--state",
        choices=["ringing", "outgoing", "connected", "hold", "ended"],
        default="connected",
        help="Initial call state when --view call is used",
    )
    args = parser.parse_args(argv)
    return PreviewApp().run(args.view, args.state)


if __name__ == "__main__":
    raise SystemExit(main())
