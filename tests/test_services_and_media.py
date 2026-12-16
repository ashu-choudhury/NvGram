"""Tests for Chat, Message, SecretChat, Settings, Call, Audio, and Speech services."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from nvgram.a11y.speech import SpeechService
from nvgram.core.event_bus import EventBus
from nvgram.core.events import SpeechAnnounceRequested
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.media.audio_service import AudioService
from nvgram.media.call_service import CallService
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService
from nvgram.services.message_service import MessageService
from nvgram.services.secret_chat_service import SecretChatService
from nvgram.services.settings_service import SettingsService


class _ServiceFakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[bytes] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._next_call_id = 100

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._incoming = asyncio.Queue()

    def push(self, payload: dict[str, Any]) -> None:
        """Deliver an unsolicited TDLib update to the gateway."""
        assert self._loop is not None and self._incoming is not None
        self._loop.call_soon_threadsafe(self._incoming.put_nowait, json.dumps(payload).encode())

    def create_client_id(self) -> int:
        return 1

    def execute(self, request: bytes) -> bytes | None:
        return json.dumps({"@type": "ok"}).encode()

    def send(self, client_id: int, request: bytes) -> None:
        req = json.loads(request)
        self.sent.append(req)
        extra = req.get("@extra")
        if extra is None or self._incoming is None or self._loop is None:
            return

        match req.get("@type"):
            case "createCall":
                self._next_call_id += 1
                resp = {"@type": "call", "id": self._next_call_id, "@extra": extra}
            case "createVideoChat":
                # td_api: createVideoChat ... = GroupCallId; groupCallId{id:int32}
                resp = {"@type": "groupCallId", "id": 555, "@extra": extra}
            case "getMe":
                resp = {"@type": "user", "id": 999, "first_name": "Me", "@extra": extra}
            case "joinVideoChat":
                # td_api: joinVideoChat ... = Text; text{text:string}
                resp = {"@type": "text", "text": "{}", "@extra": extra}
            case "importContacts":
                # td_api: importContacts ... = ImportedContacts; user_ids + importer_count
                resp = {"@type": "importedContacts", "user_ids": [42], "importer_count": [1], "@extra": extra}
            case "getChatFolder":
                resp = {
                    "@type": "chatFolder",
                    "name": {"@type": "chatFolderName", "text": {"@type": "formattedText", "text": "Work", "entities": []}, "animate_custom_emoji": False},
                    "icon": {"@type": "chatFolderIcon", "name": "Custom"},
                    "color_id": 1,
                    "is_shareable": False,
                    "pinned_chat_ids": [],
                    "included_chat_ids": [10],
                    "excluded_chat_ids": [],
                    "exclude_muted": False,
                    "exclude_read": False,
                    "exclude_archived": False,
                    "include_contacts": False,
                    "include_non_contacts": False,
                    "include_bots": False,
                    "include_groups": False,
                    "include_channels": False,
                    "@extra": extra,
                }
            case "getForumTopics":
                resp = {"@type": "forumTopics", "topics": [{"info": {"name": "General"}}], "@extra": extra}
            case "getGroupsInCommon":
                resp = {"@type": "chats", "chat_ids": [10], "@extra": extra}
            case "searchChatMessages":
                resp = {"@type": "foundChatMessages", "messages": [{"id": 99, "text": "found"}], "@extra": extra}
            case "getActiveSessions":
                resp = {"@type": "sessions", "sessions": [{"id": 1, "device_model": "Linux"}], "@extra": extra}
            case "createNewSecretChat":
                resp = {"@type": "chat", "id": -777, "@extra": extra}
            case "getSupportUser":
                resp = {"@type": "user", "id": 777000, "first_name": "Telegram", "@extra": extra}
            case "preliminaryUploadFile":
                resp = {"@type": "file", "id": 4242, "@extra": extra}
            case _:
                resp = {"@type": "ok", "@extra": extra}

        self._loop.call_soon_threadsafe(self._incoming.put_nowait, json.dumps(resp).encode())

    def receive(self, timeout: float) -> bytes | None:
        assert self._loop is not None and self._incoming is not None
        fut = asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(self._incoming.get(), timeout=timeout),
            self._loop,
        )
        try:
            return fut.result(timeout=timeout + 0.5)
        except Exception:
            return None


@pytest.mark.asyncio
async def test_chat_message_secret_settings_and_multicall(tmp_path: Path) -> None:
    bus = EventBus()
    transport = _ServiceFakeTransport()
    transport.bind(asyncio.get_running_loop())
    gateway = TDLibGateway(bus=bus, transport=transport, receive_timeout=0.05)

    client = ClientService(bus=bus)
    client.chats[10] = {"id": 10, "title": "NVGram Dev Group"}
    chats = ChatService(gateway=gateway, bus=bus, client=client)
    msgs = MessageService(gateway=gateway)
    secrets = SecretChatService(gateway=gateway)
    settings = SettingsService(gateway=gateway, data_dir=tmp_path)
    calls = CallService(gateway=gateway, bus=bus)

    await gateway.start()
    try:
        # ChatService: folders arrive through updateChatFolders and are cached
        transport.push(
            {
                "@type": "updateChatFolders",
                "chat_folders": [
                    {
                        "id": 2,
                        "name": {
                            "@type": "chatFolderName",
                            "text": {"@type": "formattedText", "text": "Work", "entities": []},
                            "animate_custom_emoji": False,
                        },
                        "icon": {"@type": "chatFolderIcon", "name": "Custom"},
                        "color_id": 0,
                        "is_shareable": False,
                        "has_my_invite_links": False,
                    }
                ],
                "main_chat_list_position": 0,
                "are_tags_enabled": False,
            }
        )
        await asyncio.sleep(0.05)
        folders = await chats.get_chat_folders()
        assert folders[0]["name"]["text"]["text"] == "Work"
        # Writing a folder must use chatFolder.name/icon, not the removed title field
        await chats.create_chat_folder("Work", [10])
        create_req = [r for r in transport.sent if r.get("@type") == "createChatFolder"][-1]
        assert "name" in create_req["folder"] and "title" not in create_req["folder"]
        assert create_req["folder"]["icon"] == {"@type": "chatFolderIcon", "name": "Custom"}
        await chats.edit_chat_folder(2, "Work", [10])
        edit_req = [r for r in transport.sent if r.get("@type") == "editChatFolder"][-1]
        assert edit_req["folder"]["icon"] == {"@type": "chatFolderIcon", "name": "Custom"}
        topics = await chats.get_forum_topics(10)
        assert topics[0]["info"]["name"] == "General"
        common = await chats.get_common_groups(user_id=42)
        assert common[0]["title"] == "NVGram Dev Group"
        support = await chats.get_support_user()
        assert support["id"] == 777000

        # MessageService: per-group search, poll, scheduled message
        found = await msgs.search_chat_messages(10, "linux", sender_user_id=42)
        assert len(found) == 1
        await msgs.send_poll(10, "Best OS?", ["Linux", "Windows"])
        await msgs.send_text(10, "Scheduled", schedule_date=1800000000)

        # Voice note preliminary upload + sendMessage
        voice_file = tmp_path / "test.ogg"
        voice_file.write_bytes(b"OggS\x00\x02")
        await msgs.send_voice_note(10, str(voice_file), duration=2)

        # SecretChatService: E2EE creation + fingerprint formatting
        sc_chat = await secrets.create_secret_chat(42)
        assert sc_chat["id"] == -777
        assert secrets.format_key_fingerprint("a1b2c3d4") == "A1B2 C3D4"

        # SettingsService: prefs persistence + active sessions
        settings.prefs.announce_typing = True
        settings.save_prefs()
        reloaded = SettingsService(gateway=gateway, data_dir=tmp_path)
        assert reloaded.prefs.announce_typing is True
        sessions = await settings.get_active_sessions()
        assert sessions[0]["device_model"] == "Linux"

        # CallService: multi-call hold, switch, hangup-resume, and group call
        c1 = await calls.start_call(42, is_video=False)
        assert calls.active_call_id == c1
        c2 = await calls.start_call(99, is_video=True)
        assert calls.active_call_id == c2
        assert calls.calls[c1].is_held is True

        await calls.switch_call(c1)
        assert calls.active_call_id == c1
        assert calls.calls[c2].is_held is True

        await calls.hang_up(c1)
        assert calls.active_call_id == c2
        assert calls.calls[c2].is_held is False

        gc_id = await calls.create_group_call(10, title="Weekly Sync")
        assert gc_id == 555
        await calls.leave_group_call(gc_id)
        assert gc_id not in calls.group_calls
    finally:
        calls.close()
        client.close()
        await gateway.stop()


@pytest.mark.asyncio
async def test_speech_and_audio_services_graceful() -> None:
    bus = EventBus()
    speech = SpeechService(bus=bus, enabled=False)
    audio = AudioService(bus=bus, earcons_enabled=False)
    try:
        await bus.publish(SpeechAnnounceRequested(text="Test announcement"))
        assert isinstance(audio.list_audio_devices(), list)
    finally:
        speech.close()
        audio.close()


@pytest.mark.asyncio
async def test_core_telegram_services_and_audio_controls(tmp_path: Path) -> None:
    bus = EventBus()
    transport = _ServiceFakeTransport()
    transport.bind(asyncio.get_running_loop())
    gateway = TDLibGateway(bus=bus, transport=transport, receive_timeout=0.05)

    client = ClientService(bus=bus)
    chats = ChatService(gateway=gateway, bus=bus, client=client)
    msgs = MessageService(gateway=gateway)
    settings = SettingsService(gateway=gateway, data_dir=tmp_path)
    calls = CallService(gateway=gateway, bus=bus)
    audio = AudioService(bus=bus, earcons_enabled=False)

    await gateway.start()
    try:
        # Folder sorting & unread filtering in ClientService
        client.chats[100] = {
            "id": 100,
            "title": "Work Chat",
            "unread_count": 2,
            "positions": [
                {"list": {"@type": "chatListMain"}, "order": 10},
                {"list": {"@type": "chatListFolder", "chat_folder_id": 7}, "order": 50},
            ],
        }
        client.chats[200] = {
            "id": 200,
            "title": "Read Chat",
            "unread_count": 0,
            "positions": [{"list": {"@type": "chatListMain"}, "order": 20}],
        }
        assert [c["id"] for c in client.get_sorted_chats("chatListFolder", folder_id=7)] == [100]
        assert [c["id"] for c in client.get_unread_chats()] == [100]

        # ChatService core methods
        await chats.toggle_chat_marked_as_unread(200, True)
        await chats.search_chats_local("Work")
        await chats.search_contacts("Alice")
        await chats.open_or_create_private_chat(42)
        await chats.add_contact("+15551234", "Alice")
        await chats.create_supergroup("Announcements", is_channel=True)
        await chats.join_chat(100)
        await chats.leave_chat(100)
        await chats.get_pinned_messages(100)

        # MessageService attachments, bots, polls, scheduling, reactions
        doc = tmp_path / "readme.txt"
        doc.write_text("hello")
        await msgs.send_document(100, str(doc), caption="doc")
        await msgs.send_photo(100, str(doc), caption="pic")
        await msgs.send_bot_start(999, 100)
        await msgs.click_inline_button(100, 1, "b2s=")
        await msgs.get_inline_bot_results(999, 100, "gif")
        await msgs.send_inline_result(100, 123, "res1")
        await msgs.set_poll_answer(100, 5, [0])
        await msgs.stop_poll(100, 5)
        await msgs.get_scheduled_messages(100)
        await msgs.get_message_viewers(100, 5)
        await msgs.remove_reaction(100, 5, "👍")
        await msgs.parse_markdown_entities("**bold**")

        # SettingsService & CallService
        await settings.update_profile("Ashu", "C", bio="Builder")
        await settings.set_username("@ashu")
        await settings.get_blocked_users()
        await settings.toggle_proxy(1, True)
        # The fake TDLib response has no real ICE transport. Keep media local to this test.
        from unittest.mock import AsyncMock
        calls._webrtc = AsyncMock()
        calls._webrtc.create_call.return_value = '{"ssrc":1234}'
        calls._apply_audio_devices = AsyncMock()
        await calls.join_group_call(100, 555)
        await calls.raise_hand(555)
        await calls.end_group_call(555)

        # AudioService seek & speed + startup-sync/muted suppression
        audio._play_pcm = b"\x00\x01" * 48000 * 10
        audio._play_msg_id = 1
        assert audio.seek_relative(2.0) is True
        assert audio._play_offset == 2 * 48000 * 2
        assert audio.cycle_playback_speed() == 1.25
        assert audio.cycle_playback_speed() == 1.5

        # Startup-sync old message & muted chat must not trigger sound cooldown
        from nvgram.core.events import NewMessageReceived

        audio2 = AudioService(bus=bus, earcons_enabled=True, client=client)
        await audio2._on_new_message(
            NewMessageReceived(chat_id=100, message={"id": 1, "date": 1000, "is_outgoing": False})
        )
        assert audio2._last_msg_sound_at == 0.0
        client.chats[100]["notification_settings"] = {"mute_for": 2147483647}
        await audio2._on_new_message(
            NewMessageReceived(
                chat_id=100,
                message={"id": 2, "date": int(audio2._started_at) + 5, "is_outgoing": False},
            )
        )
        assert audio2._last_msg_sound_at == 0.0
        audio2.close()

        # Unigram-style message entity & inline button extraction (including UTF-16 emoji offsets)
        from nvgram.ui.chat_panel import extract_message_interactive_items

        sample_msg = {
            "id": 999,
            "content": {
                "@type": "messageText",
                "text": {
                    "@type": "formattedText",
                    "text": "👋 /start https://example.com @mybot",
                    "entities": [
                        {"offset": 3, "length": 6, "type": {"@type": "textEntityTypeBotCommand"}},
                        {"offset": 10, "length": 19, "type": {"@type": "textEntityTypeUrl"}},
                        {"offset": 30, "length": 6, "type": {"@type": "textEntityTypeMention"}},
                    ],
                },
            },
            "reply_markup": {
                "@type": "replyMarkupInlineKeyboard",
                "rows": [
                    [
                        {
                            "text": "Confirm",
                            "type": {"@type": "inlineKeyboardButtonTypeCallback", "data": "b2s="},
                        },
                        {
                            "text": "Docs",
                            "type": {"@type": "inlineKeyboardButtonTypeUrl", "url": "https://t.me"},
                        },
                    ]
                ],
            },
        }
        items = extract_message_interactive_items(sample_msg)
        assert [it["kind"] for it in items] == ["populate", "url", "open_mention", "callback", "url"]
        assert items[0]["value"] == "/start "
        assert items[1]["value"] == "https://example.com"
        assert items[2]["value"] == "mybot"
        assert items[3]["label"] == "Button: Confirm"
        assert items[4]["value"] == "https://t.me"

        # Regex fallback when TDLib omits entities
        plain_msg = {
            "id": 1000,
            "content": {
                "@type": "messageText",
                "text": {"@type": "formattedText", "text": "Visit https://example.org or /help @admin"},
            },
        }
        plain_items = extract_message_interactive_items(plain_msg)
        assert [it["value"] for it in plain_items] == ["https://example.org", "/help ", "admin"]

        sent_types = [req["@type"] for req in transport.sent]
        for expected in (
            "toggleChatIsMarkedAsUnread",
            "searchChats",
            "searchContacts",
            "createPrivateChat",
            "addContact",
            "createNewSupergroupChat",
            "joinChat",
            "leaveChat",
            "sendBotStartMessage",
            "getCallbackQueryAnswer",
            "getInlineQueryResults",
            "sendInlineQueryResultMessage",
            "setPollAnswer",
            "stopPoll",
            "getChatScheduledMessages",
            "getMessageViewers",
            "removeMessageReaction",
            "parseTextEntities",
            "setName",
            "setBio",
            "setUsername",
            "getBlockedMessageSenders",
            "enableProxy",
            "joinVideoChat",
            "toggleGroupCallParticipantIsHandRaised",
            "endGroupCall",
        ):
            assert expected in sent_types
    finally:
        audio.close()
        calls.close()
        client.close()
        await gateway.stop()
