"""Unigram-style ClientService: normalized in-memory cache and TDLib update router."""

from __future__ import annotations

from typing import Any

from nvgram.services.integrated import draft_text
from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    CallStateChanged,
    ChatActionUpdated,
    ChatDraftUpdated,
    ChatFoldersUpdated,
    ChatOnlineCountChanged,
    ChatPositionUpdated,
    ChatUnreadMarked,
    ChatUpdated,
    ConnectionStateChanged,
    FileDownloadProgress,
    GroupCallUpdated,
    MessageEdited,
    MessageInteractionUpdated,
    MessageSendFailed,
    MessageSendSucceeded,
    MessagesDeleted,
    NewMessageReceived,
    SecretChatUpdated,
    TDLibUpdateEvent,
    UserStatusChanged,
    UserUpdated,
)


def format_user_status(status: dict[str, Any] | None) -> str:
    """Convert a TDLib UserStatus object into a human-readable, screen-reader-friendly string."""
    if not status:
        return "last seen a long time ago"
    match status.get("@type"):
        case "userStatusOnline":
            return "online"
        case "userStatusOffline":
            return "last seen recently"
        case "userStatusRecently":
            return "last seen recently"
        case "userStatusLastWeek":
            return "last seen within a week"
        case "userStatusLastMonth":
            return "last seen within a month"
        case _:
            return "last seen a long time ago"


class ClientService:
    """Maintains normalized Telegram state and translates TDLib updates into DomainEvents."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self.users: dict[int, dict[str, Any]] = {}
        self.chats: dict[int, dict[str, Any]] = {}
        self.supergroups: dict[int, dict[str, Any]] = {}
        self.basic_groups: dict[int, dict[str, Any]] = {}
        self.secret_chats: dict[int, dict[str, Any]] = {}
        self.online_counts: dict[int, int] = {}
        self.chat_folders: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}
        self.connection_state: str = "connectionStateConnecting"
        self._unsub = self._bus.subscribe(TDLibUpdateEvent, self._on_tdlib_update, weak=False)

    @property
    def my_user_id(self) -> int:
        """Return the signed-in user's TDLib ID, or 0 if not yet known."""
        try:
            return int(self.options.get("my_id") or 0)
        except (TypeError, ValueError):
            return 0

    def close(self) -> None:
        """Unsubscribe from the EventBus."""
        self._unsub()

    async def _on_tdlib_update(self, event: TDLibUpdateEvent) -> None:
        data = event.data
        match event.update_type:
            case "updateConnectionState":
                state = str(data.get("state", {}).get("@type", ""))
                self.connection_state = state
                await self._bus.publish(ConnectionStateChanged(state=state))

            case "updateOption":
                name = str(data.get("name", ""))
                value = data.get("value", {})
                self.options[name] = value.get("value") if isinstance(value, dict) else value

            case "updateUser":
                user = data.get("user", {})
                user_id = int(user["id"])
                self.users[user_id] = user
                await self._bus.publish(UserUpdated(user_id=user_id, user=user))

            case "updateUserStatus":
                user_id = int(data["user_id"])
                status = data.get("status", {})
                if user_id in self.users:
                    self.users[user_id]["status"] = status
                await self._bus.publish(
                    UserStatusChanged(user_id=user_id, status_text=format_user_status(status))
                )

            case "updateNewChat":
                chat = data.get("chat", {})
                chat_id = int(chat["id"])
                self.chats[chat_id] = chat
                await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=chat))

            case "updateChatTitle":
                chat_id = int(data["chat_id"])
                if chat_id in self.chats:
                    self.chats[chat_id]["title"] = data.get("title", "")
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatLastMessage":
                chat_id = int(data["chat_id"])
                if chat_id in self.chats:
                    self.chats[chat_id]["last_message"] = data.get("last_message")
                    if "positions" in data:
                        self.chats[chat_id]["positions"] = data["positions"]
                    for pos in data.get("positions", ()):
                        await self._emit_position(chat_id, pos)
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatPosition":
                chat_id = int(data["chat_id"])
                pos = data.get("position", {})
                if chat_id in self.chats and pos:
                    self._upsert_position(self.chats[chat_id], pos)
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))
                await self._emit_position(chat_id, pos)

            case "updateChatReadInbox":
                chat_id = int(data["chat_id"])
                if chat_id in self.chats:
                    self.chats[chat_id]["unread_count"] = data.get("unread_count", 0)
                    if "last_read_inbox_message_id" in data:
                        self.chats[chat_id]["last_read_inbox_message_id"] = int(
                            data["last_read_inbox_message_id"]
                        )
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatDraftMessage":
                chat_id = int(data["chat_id"])
                draft = data.get("draft_message")
                if chat_id in self.chats:
                    self.chats[chat_id]["draft_message"] = draft
                await self._bus.publish(ChatDraftUpdated(chat_id=chat_id, draft_text=draft_text(draft)))

            case "updateChatUnreadMentionCount" | "updateChatUnreadReactionCount":
                chat_id = int(data["chat_id"])
                key = "unread_mention_count" if "unread_mention_count" in data else "unread_reaction_count"
                if chat_id in self.chats:
                    self.chats[chat_id][key] = int(data.get(key, 0))
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatReadOutbox":
                chat_id = int(data["chat_id"])
                if chat_id in self.chats:
                    self.chats[chat_id]["last_read_outbox_message_id"] = int(
                        data.get("last_read_outbox_message_id", 0)
                    )
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatOnlineMemberCount":
                chat_id = int(data["chat_id"])
                count = int(data.get("online_member_count", 0))
                self.online_counts[chat_id] = count
                await self._bus.publish(ChatOnlineCountChanged(chat_id=chat_id, online_count=count))

            case "updateChatNotificationSettings":
                chat_id = int(data["chat_id"])
                settings = dict(data.get("notification_settings") or {})
                if chat_id in self.chats:
                    self.chats[chat_id]["notification_settings"] = settings
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))

            case "updateChatAction":
                chat_id = int(data["chat_id"])
                sender = data.get("sender_id", {})
                uid = int(sender.get("user_id", 0)) if sender.get("@type") == "messageSenderUser" else 0
                action_type = str(data.get("action", {}).get("@type", ""))
                action_map = {
                    "chatActionTyping": "typing...",
                    "chatActionRecordingVoiceNote": "recording voice...",
                    "chatActionRecordingVideoNote": "recording video...",
                    "chatActionUploadingPhoto": "sending photo...",
                    "chatActionUploadingVideo": "sending video...",
                    "chatActionUploadingDocument": "sending file...",
                    "chatActionCancel": "",
                }
                await self._bus.publish(
                    ChatActionUpdated(
                        chat_id=chat_id,
                        user_id=uid,
                        action_text=action_map.get(action_type, ""),
                    )
                )

            case "updateMessageInteractionInfo":
                chat_id = int(data["chat_id"])
                message_id = int(data["message_id"])
                info = data.get("interaction_info") or {}
                await self._bus.publish(
                    MessageInteractionUpdated(
                        chat_id=chat_id,
                        message_id=message_id,
                        interaction_info=info,
                    )
                )

            case "updateFile":
                f = data.get("file", {})
                local = f.get("local", {})
                await self._bus.publish(
                    FileDownloadProgress(
                        file_id=int(f.get("id", 0)),
                        local_path=str(local.get("path", "")),
                        downloaded_size=int(local.get("downloaded_size", 0)),
                        expected_size=int(f.get("expected_size", 0) or f.get("size", 0)),
                        is_downloading_active=bool(local.get("is_downloading_active", False)),
                        is_downloading_completed=bool(local.get("is_downloading_completed", False)),
                    )
                )

            case "updateNewMessage":
                msg = data.get("message", {})
                chat_id = int(msg["chat_id"])
                await self._bus.publish(NewMessageReceived(chat_id=chat_id, message=msg))

            case "updateMessageSendSucceeded":
                msg = data.get("message", {})
                await self._bus.publish(
                    MessageSendSucceeded(
                        chat_id=int(msg.get("chat_id", 0)),
                        old_message_id=int(data.get("old_message_id", 0)),
                        message=msg,
                    )
                )

            case "updateMessageSendFailed":
                msg = data.get("message", {})
                err = data.get("error", {})
                await self._bus.publish(
                    MessageSendFailed(
                        chat_id=int(msg.get("chat_id", 0)),
                        message=msg,
                        error=str(err.get("message", "send failed")),
                        old_message_id=int(data.get("old_message_id", msg.get("id", 0))),
                    )
                )

            case "updateMessageContent":
                chat_id = int(data["chat_id"])
                message_id = int(data["message_id"])
                content = data.get("new_content", {})
                await self._bus.publish(
                    MessageEdited(chat_id=chat_id, message_id=message_id, content=content)
                )

            case "updateDeleteMessages":
                if data.get("is_permanent", False):
                    chat_id = int(data["chat_id"])
                    ids = tuple(int(mid) for mid in data.get("message_ids", ()))
                    await self._bus.publish(MessagesDeleted(chat_id=chat_id, message_ids=ids))

            case "updateSupergroup":
                sg = data.get("supergroup", {})
                self.supergroups[int(sg["id"])] = sg

            case "updateBasicGroup":
                bg = data.get("basic_group", {})
                self.basic_groups[int(bg["id"])] = bg

            case "updateSecretChat":
                sc = data.get("secret_chat", {})
                sc_id = int(sc["id"])
                self.secret_chats[sc_id] = sc
                await self._bus.publish(SecretChatUpdated(secret_chat_id=sc_id, secret_chat=sc))

            case "updateCall":
                call = data.get("call", {})
                state_obj = call.get("state", {})
                emojis = tuple(str(e) for e in state_obj.get("emojis", ()))
                await self._bus.publish(
                    CallStateChanged(
                        call_id=int(call["id"]),
                        user_id=int(call["user_id"]),
                        state=str(state_obj.get("@type", "")),
                        is_video=bool(call.get("is_video", False)),
                        is_outgoing=bool(call.get("is_outgoing", False)),
                        emojis=emojis,
                        reason=str((state_obj.get("error") or {}).get("message")
                                   or (state_obj.get("reason") or {}).get("@type") or ""),
                    )
                )

            case "updateGroupCall":
                gc = data.get("group_call", {})
                await self._bus.publish(GroupCallUpdated(group_call_id=int(gc["id"]), data=gc))

            case "updateChatFolders":
                folders = list(data.get("chat_folders", ()))
                self.chat_folders = folders
                await self._bus.publish(ChatFoldersUpdated(folders=tuple(folders)))

            case "updateChatIsMarkedAsUnread":
                chat_id = int(data["chat_id"])
                marked = bool(data.get("is_marked_as_unread", False))
                if chat_id in self.chats:
                    self.chats[chat_id]["is_marked_as_unread"] = marked
                    await self._bus.publish(ChatUpdated(chat_id=chat_id, chat=self.chats[chat_id]))
                await self._bus.publish(ChatUnreadMarked(chat_id=chat_id, is_marked_as_unread=marked))

    async def _emit_position(self, chat_id: int, pos: dict[str, Any]) -> None:
        order = int(pos.get("order", 0))
        list_type = str(pos.get("list", {}).get("@type", "chatListMain"))
        await self._bus.publish(
            ChatPositionUpdated(chat_id=chat_id, order=order, list_type=list_type)
        )

    @staticmethod
    def _pos_matches(pos: dict[str, Any], list_type: str, folder_id: int = 0) -> bool:
        lst = pos.get("list", {})
        if lst.get("@type") != list_type:
            return False
        if list_type == "chatListFolder":
            return int(lst.get("chat_folder_id", 0)) == folder_id
        return True

    @staticmethod
    def _upsert_position(chat: dict[str, Any], new_pos: dict[str, Any]) -> None:
        lst = new_pos.get("list", {})
        list_type = lst.get("@type")
        folder_id = int(lst.get("chat_folder_id", 0))
        positions = [
            p
            for p in chat.get("positions", [])
            if not ClientService._pos_matches(p, str(list_type or ""), folder_id)
        ]
        if int(new_pos.get("order", 0)) > 0:
            positions.append(new_pos)
        chat["positions"] = positions

    @staticmethod
    def _chat_order_in_list(chat: dict[str, Any], list_type: str, folder_id: int = 0) -> int:
        for pos in chat.get("positions", ()):
            if ClientService._pos_matches(pos, list_type, folder_id):
                return int(pos.get("order", 0))
        return 0

    def get_sorted_chats(
        self, list_type: str = "chatListMain", folder_id: int = 0
    ) -> list[dict[str, Any]]:
        """Return chats belonging to list_type (or folder_id), sorted descending by TDLib order."""
        items: list[tuple[int, dict[str, Any]]] = []
        for chat in self.chats.copy().values():
            order = self._chat_order_in_list(chat, list_type, folder_id)
            if order > 0:
                items.append((order, chat))
        items.sort(key=lambda pair: pair[0], reverse=True)
        return [chat for _, chat in items]

    def unread_by_folder(self):
        counts = {}
        for chat in self.chats.copy().values():
            if not (chat.get("unread_count") or chat.get("is_marked_as_unread")):
                continue
            for pos in chat.get("positions", ()):
                if int(pos.get("order", 0)) <= 0:
                    continue
                folder = pos.get("list", {})
                key = (folder.get("@type"), int(folder.get("chat_folder_id", 0)))
                counts[key] = counts.get(key, 0) + 1
        return counts

    def get_unread_chats(self) -> list[dict[str, Any]]:
        """Return main chats that have unread messages or are manually marked unread."""
        return [
            c
            for c in self.get_sorted_chats("chatListMain")
            if int(c.get("unread_count", 0)) > 0 or bool(c.get("is_marked_as_unread", False))
        ]

    def get_archive_count(self) -> int:
        """Return number of chats currently in chatListArchive."""
        return sum(
            1 for chat in self.chats.values() if self._chat_order_in_list(chat, "chatListArchive") > 0
        )
