"""Chat list, folders, forum topics, profiles, contacts, and global search service."""

from __future__ import annotations

from typing import Any

from nvgram.core.event_bus import EventBus
from nvgram.core.tdlib_gateway import TDLibError, TDLibGateway
from nvgram.services.client_service import ClientService


class ChatService:
    """High-level async API for chats, folders, topics, profiles, and search."""

    def __init__(
        self,
        gateway: TDLibGateway,
        bus: EventBus,
        client: ClientService,
    ) -> None:
        self._gateway = gateway
        self._bus = bus
        self._client = client

    async def load_chats(
        self, list_type: str = "chatListMain", limit: int = 50, folder_id: int = 0
    ) -> None:
        """Request TDLib to load chats into the specified list (Main, Archive, or Folder)."""
        chat_list: dict[str, Any] = {"@type": list_type}
        if list_type == "chatListFolder":
            chat_list["chat_folder_id"] = folder_id
        await self._gateway.request(
            {
                "@type": "loadChats",
                "chat_list": chat_list,
                "limit": limit,
            }
        )

    async def load_all_chats(
        self,
        list_type: str = "chatListMain",
        folder_id: int = 0,
        batch_size: int = 100,
        max_batches: int = 100,
    ) -> None:
        """Load every chat in *list_type* until TDLib reports 404 (end of list)."""
        for _ in range(max_batches):
            try:
                await self.load_chats(list_type=list_type, limit=batch_size, folder_id=folder_id)
            except TDLibError as err:
                if err.code == 404:
                    break
                raise

    async def open_chat(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "openChat", "chat_id": chat_id})

    async def get_chat(self, chat_id: int) -> dict[str, Any]:
        return await self._gateway.request({"@type": "getChat", "chat_id": chat_id})

    async def get_supergroup(self, supergroup_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "getSupergroup", "supergroup_id": supergroup_id}
        )

    async def close_chat(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "closeChat", "chat_id": chat_id})

    async def send_chat_action(self, chat_id: int, action_type: str = "chatActionTyping") -> None:
        """Notify Telegram that the user is typing or recording in a chat."""
        await self._gateway.request(
            {
                "@type": "sendChatAction",
                "chat_id": chat_id,
                "topic_id": None,
                "business_connection_id": "",
                "action": {"@type": action_type},
            }
        )

    async def set_online(self, online: bool) -> None:
        """Inform TDLib whether the client window is actively focused."""
        await self._gateway.request(
            {
                "@type": "setOption",
                "name": "online",
                "value": {"@type": "optionValueBoolean", "value": online},
            }
        )

    async def set_chat_draft(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: int = 0,
    ) -> None:
        draft = None
        if text:
            draft = {
                "@type": "draftMessage",
                "reply_to": (
                    {
                        "@type": "inputMessageReplyToMessage",
                        "message_id": reply_to_message_id,
                        "quote": None,
                        "checklist_task_id": 0,
                        "poll_option_id": "",
                    }
                    if reply_to_message_id
                    else None
                ),
                "date": 0,
                "content": {
                    "@type": "draftMessageContentText",
                    "text": {"@type": "formattedText", "text": text, "entities": []},
                    "link_preview_options": None,
                },
                "effect_id": 0,
                "suggested_post_info": None,
            }
        await self._gateway.request(
            {
                "@type": "setChatDraftMessage",
                "chat_id": chat_id,
                "topic_id": None,
                "draft_message": draft,
            }
        )

    async def toggle_chat_pinned(
        self,
        chat_id: int,
        is_pinned: bool,
        list_type: str = "chatListMain",
        folder_id: int = 0,
    ) -> None:
        chat_list: dict[str, Any] = {"@type": list_type}
        if list_type == "chatListFolder":
            chat_list["chat_folder_id"] = folder_id
        await self._gateway.request(
            {
                "@type": "toggleChatIsPinned",
                "chat_list": chat_list,
                "chat_id": chat_id,
                "is_pinned": is_pinned,
            }
        )

    async def move_chat_to_archive(self, chat_id: int, archive: bool = True) -> None:
        target = "chatListArchive" if archive else "chatListMain"
        await self._gateway.request(
            {
                "@type": "addChatToList",
                "chat_id": chat_id,
                "chat_list": {"@type": target},
            }
        )

    async def mark_all_as_read(self, chat_id: int, message_ids: list[int]) -> None:
        await self._gateway.request(
            {
                "@type": "viewMessages",
                "chat_id": chat_id,
                "message_ids": message_ids,
                "force_read": True,
            }
        )

    async def toggle_chat_marked_as_unread(self, chat_id: int, is_marked: bool) -> None:
        await self._gateway.request(
            {
                "@type": "toggleChatIsMarkedAsUnread",
                "chat_id": chat_id,
                "is_marked_as_unread": is_marked,
            }
        )

    # --- Chat Folders ---

    async def get_chat_folders(self) -> list[dict[str, Any]]:
        """Return the user's chat folders.

        TDLib has no "list my folders" request: folders arrive once through
        ``updateChatFolders`` and ClientService caches them, so read that cache
        instead of the removed ``getChatFilters`` call.
        """
        return [dict(folder) for folder in self._client.chat_folders]

    @staticmethod
    def _chat_folder_payload(
        title: str,
        included_chat_ids: list[int],
        *,
        include_contacts: bool = False,
        include_non_contacts: bool = False,
        include_groups: bool = False,
        include_channels: bool = False,
        include_bots: bool = False,
        exclude_read: bool = False,
        exclude_muted: bool = False,
    ) -> dict[str, Any]:
        """Build a complete ``chatFolder``; TDLib replaces the whole object on edit."""
        return {
            "@type": "chatFolder",
            "name": {
                "@type": "chatFolderName",
                "text": {"@type": "formattedText", "text": title, "entities": []},
                "animate_custom_emoji": False,
            },
            "icon": {"@type": "chatFolderIcon", "name": "Custom"},
            "color_id": 0,
            "is_shareable": False,
            "pinned_chat_ids": [],
            "included_chat_ids": included_chat_ids,
            "excluded_chat_ids": [],
            "exclude_muted": exclude_muted,
            "exclude_read": exclude_read,
            "exclude_archived": False,
            "include_contacts": include_contacts,
            "include_non_contacts": include_non_contacts,
            "include_bots": include_bots,
            "include_groups": include_groups,
            "include_channels": include_channels,
        }

    async def create_chat_folder(
        self,
        title: str,
        included_chat_ids: list[int],
        *,
        include_contacts: bool = False,
        include_non_contacts: bool = False,
        include_groups: bool = False,
        include_channels: bool = False,
        include_bots: bool = False,
        exclude_read: bool = False,
        exclude_muted: bool = False,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "createChatFolder",
                "folder": self._chat_folder_payload(
                    title,
                    included_chat_ids,
                    include_contacts=include_contacts,
                    include_non_contacts=include_non_contacts,
                    include_groups=include_groups,
                    include_channels=include_channels,
                    include_bots=include_bots,
                    exclude_read=exclude_read,
                    exclude_muted=exclude_muted,
                ),
            }
        )

    async def edit_chat_folder(
        self,
        folder_id: int,
        title: str,
        included_chat_ids: list[int],
        *,
        include_contacts: bool = False,
        include_non_contacts: bool = False,
        include_groups: bool = False,
        include_channels: bool = False,
        include_bots: bool = False,
        exclude_read: bool = False,
        exclude_muted: bool = False,
    ) -> dict[str, Any]:
        folder = self._chat_folder_payload(
            title,
            included_chat_ids,
            include_contacts=include_contacts,
            include_non_contacts=include_non_contacts,
            include_groups=include_groups,
            include_channels=include_channels,
            include_bots=include_bots,
            exclude_read=exclude_read,
            exclude_muted=exclude_muted,
        )
        try:
            current = await self._gateway.request(
                {"@type": "getChatFolder", "chat_folder_id": folder_id}
            )
        except Exception:
            current = {}
        if current.get("icon"):
            folder["icon"] = current["icon"]
        folder["color_id"] = int(current.get("color_id", 0) or 0)
        return await self._gateway.request(
            {"@type": "editChatFolder", "chat_folder_id": folder_id, "folder": folder}
        )

    async def delete_chat_folder(self, folder_id: int) -> None:
        await self._gateway.request(
            {"@type": "deleteChatFolder", "chat_folder_id": folder_id, "leave_chat_ids": []}
        )

    # --- Forum Topics ---

    async def get_forum_topics(
        self,
        chat_id: int,
        query: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "getForumTopics",
                "chat_id": chat_id,
                "query": query,
                "icon_custom_emoji_id": 0,
                "exclude_open": False,
                "exclude_closed": False,
                "offset_date": 0,
                "offset_message_id": 0,
                "offset_forum_topic_id": 0,
                "limit": limit,
            }
        )
        return list(res.get("topics", []))

    async def create_forum_topic(self, chat_id: int, name: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "createForumTopic",
                "chat_id": chat_id,
                "name": name,
                "is_name_implicit": False,
                # Default Telegram topic blue; 0 would leave the icon unset.
                "icon": {"@type": "forumTopicIcon", "color": 0x6FB9F0, "custom_emoji_id": 0},
            }
        )

    async def close_forum_topic(
        self, chat_id: int, forum_topic_id: int, is_closed: bool
    ) -> None:
        await self._gateway.request(
            {
                "@type": "toggleForumTopicIsClosed",
                "chat_id": chat_id,
                "forum_topic_id": forum_topic_id,
                "is_closed": is_closed,
            }
        )

    async def toggle_forum_topic_pinned(
        self, chat_id: int, forum_topic_id: int, is_pinned: bool
    ) -> None:
        await self._gateway.request(
            {
                "@type": "toggleForumTopicIsPinned",
                "chat_id": chat_id,
                "forum_topic_id": forum_topic_id,
                "is_pinned": is_pinned,
            }
        )

    async def delete_forum_topic(self, chat_id: int, forum_topic_id: int) -> None:
        await self._gateway.request(
            {
                "@type": "deleteForumTopic",
                "chat_id": chat_id,
                "forum_topic_id": forum_topic_id,
            }
        )

    # --- Groups, Channels, Invite Links & Pinned Messages ---

    async def create_basic_group(self, title: str, user_ids: list[int]) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "createNewBasicGroupChat",
                "user_ids": user_ids,
                "title": title.strip(),
                "message_auto_delete_time": 0,
            }
        )

    async def create_supergroup(
        self, title: str, *, is_channel: bool = False, description: str = ""
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "createNewSupergroupChat",
                "title": title.strip(),
                "is_forum": False,
                "is_channel": is_channel,
                "description": description.strip(),
                "location": None,
                "message_auto_delete_time": 0,
                "for_import": False,
            }
        )

    async def join_chat(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "joinChat", "chat_id": chat_id})

    async def leave_chat(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "leaveChat", "chat_id": chat_id})

    async def delete_chat_history(
        self, chat_id: int, *, remove_from_chat_list: bool = True, revoke: bool = False
    ) -> None:
        await self._gateway.request(
            {
                "@type": "deleteChatHistory",
                "chat_id": chat_id,
                "remove_from_chat_list": remove_from_chat_list,
                "revoke": revoke,
            }
        )

    async def check_invite_link(self, invite_link: str) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "checkChatInviteLink", "invite_link": invite_link.strip()}
        )

    async def join_by_invite_link(self, invite_link: str) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "joinChatByInviteLink", "invite_link": invite_link.strip()}
        )

    async def set_chat_title(self, chat_id: int, title: str) -> None:
        await self._gateway.request(
            {"@type": "setChatTitle", "chat_id": chat_id, "title": title.strip()}
        )

    async def set_chat_description(self, chat_id: int, description: str) -> None:
        await self._gateway.request(
            {"@type": "setChatDescription", "chat_id": chat_id, "description": description.strip()}
        )

    async def set_chat_member_status(
        self, chat_id: int, user_id: int, status: dict[str, Any]
    ) -> None:
        await self._gateway.request(
            {
                "@type": "setChatMemberStatus",
                "chat_id": chat_id,
                "member_id": {"@type": "messageSenderUser", "user_id": user_id},
                "status": status,
            }
        )

    async def add_chat_members(self, chat_id: int, user_ids: list[int]) -> None:
        await self._gateway.request(
            {"@type": "addChatMembers", "chat_id": chat_id, "user_ids": user_ids}
        )

    async def get_pinned_messages(
        self, chat_id: int, limit: int = 50, from_message_id: int = 0
    ) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "searchChatMessages",
                "chat_id": chat_id,
                "query": "",
                "from_message_id": from_message_id,
                "offset": 0,
                "limit": limit,
                "filter": {"@type": "searchMessagesFilterPinned"},
            }
        )
        return list(res.get("messages", []))

    async def get_all_pinned_messages(
        self, chat_id: int, *, max_messages: int = 500
    ) -> list[dict[str, Any]]:
        """Fetch all pinned messages in *chat_id* by paginating backwards."""
        collected: list[dict[str, Any]] = []
        seen: set[int] = set()
        from_id = 0
        while len(collected) < max_messages:
            batch = await self.get_pinned_messages(chat_id, limit=50, from_message_id=from_id)
            if not batch:
                break
            fresh = [m for m in batch if int(m.get("id", 0)) not in seen]
            if not fresh:
                break
            for m in fresh:
                seen.add(int(m.get("id", 0)))
                collected.append(m)
            next_from = int(batch[-1].get("id", 0))
            if not next_from or next_from == from_id or len(batch) < 50:
                break
            from_id = next_from
        return collected

    async def unpin_message(self, chat_id: int, message_id: int) -> None:
        await self._gateway.request(
            {"@type": "unpinChatMessage", "chat_id": chat_id, "message_id": message_id}
        )

    async def unpin_all_messages(self, chat_id: int) -> None:
        await self._gateway.request(
            {"@type": "unpinAllChatMessages", "chat_id": chat_id}
        )

    async def set_chat_permissions(
        self, chat_id: int, updates: dict[str, bool]
    ) -> dict[str, Any]:
        """Update group member permissions while preserving untouched flags."""
        existing = dict((self._client.chats.get(chat_id) or {}).get("permissions") or {})
        perms: dict[str, Any] = {"@type": "chatPermissions", **existing, **updates}
        await self._gateway.request(
            {"@type": "setChatPermissions", "chat_id": chat_id, "permissions": perms}
        )
        if chat_id in self._client.chats:
            self._client.chats[chat_id]["permissions"] = dict(perms)
        return perms

    async def set_chat_slow_mode_delay(self, chat_id: int, delay_seconds: int) -> None:
        await self._gateway.request(
            {
                "@type": "setChatSlowModeDelay",
                "chat_id": chat_id,
                "slow_mode_delay": int(delay_seconds),
            }
        )

    async def set_chat_auto_delete_time(self, chat_id: int, seconds: int) -> None:
        await self._gateway.request(
            {
                "@type": "setChatMessageAutoDeleteTime",
                "chat_id": chat_id,
                "message_auto_delete_time": int(seconds),
            }
        )

    async def set_supergroup_username(self, supergroup_id: int, username: str) -> None:
        await self._gateway.request(
            {
                "@type": "setSupergroupUsername",
                "supergroup_id": int(supergroup_id),
                "username": username.strip().lstrip("@"),
            }
        )

    async def toggle_supergroup_history_available(
        self, supergroup_id: int, is_available: bool
    ) -> None:
        await self._gateway.request(
            {
                "@type": "toggleSupergroupIsAllHistoryAvailable",
                "supergroup_id": int(supergroup_id),
                "is_all_history_available": bool(is_available),
            }
        )

    async def toggle_supergroup_is_forum(self, supergroup_id: int, is_forum: bool) -> None:
        await self._gateway.request(
            {
                "@type": "toggleSupergroupIsForum",
                "supergroup_id": int(supergroup_id),
                "is_forum": bool(is_forum),
            }
        )

    async def get_chat_invite_links(
        self,
        chat_id: int,
        *,
        creator_user_id: int | None = None,
        is_revoked: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        uid = int(creator_user_id or getattr(self._client, "my_user_id", 0) or 0)
        if not uid:
            me = await self._gateway.request({"@type": "getMe"})
            uid = int(me.get("id", 0))
        res = await self._gateway.request(
            {
                "@type": "getChatInviteLinks",
                "chat_id": chat_id,
                "creator_user_id": uid,
                "is_revoked": bool(is_revoked),
                "offset_date": 0,
                "offset_invite_link": "",
                "limit": int(limit),
            }
        )
        return list(res.get("invite_links", []))

    async def create_chat_invite_link(
        self,
        chat_id: int,
        *,
        name: str = "",
        expiration_date: int = 0,
        member_limit: int = 0,
        creates_join_request: bool = False,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "createChatInviteLink",
                "chat_id": chat_id,
                "name": name.strip(),
                "expiration_date": int(expiration_date),
                "member_limit": int(member_limit),
                "creates_join_request": bool(creates_join_request),
            }
        )

    async def revoke_chat_invite_link(self, chat_id: int, invite_link: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "revokeChatInviteLink",
                "chat_id": chat_id,
                "invite_link": invite_link,
            }
        )

    async def replace_primary_invite_link(self, chat_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "replacePrimaryChatInviteLink", "chat_id": chat_id}
        )

    # --- Global Search & Profiles ---

    async def search_chats_local(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {"@type": "searchChats", "query": query, "limit": limit}
        )
        return [
            self._client.chats[cid]
            for cid in res.get("chat_ids", [])
            if cid in self._client.chats
        ]

    async def search_contacts(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {"@type": "searchContacts", "query": query, "limit": limit}
        )
        return [
            self._client.users[uid]
            for uid in res.get("user_ids", [])
            if uid in self._client.users
        ]

    async def search_public_chats(self, query: str) -> list[dict[str, Any]]:
        res = await self._gateway.request({"@type": "searchPublicChats", "query": query})
        return [
            self._client.chats[cid]
            for cid in res.get("chat_ids", [])
            if cid in self._client.chats
        ]

    async def open_or_create_private_chat(self, user_id: int) -> dict[str, Any]:
        chat = await self._gateway.request({"@type": "createPrivateChat", "user_id": user_id, "force": False})
        if "id" in chat:
            self._client.chats[int(chat["id"])] = chat
        return chat

    async def get_saved_messages_chat(self) -> dict[str, Any]:
        my_id = self._client.options.get("my_id")
        if not my_id:
            me = await self._gateway.request({"@type": "getMe"})
            my_id = int(me["id"])
        return await self.open_or_create_private_chat(int(my_id))

    async def get_user_full_info(self, user_id: int) -> dict[str, Any]:
        return await self._gateway.request({"@type": "getUserFullInfo", "user_id": user_id})

    async def get_supergroup_full_info(self, supergroup_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "getSupergroupFullInfo", "supergroup_id": supergroup_id}
        )

    async def get_supergroup_members(
        self,
        supergroup_id: int,
        offset: int = 0,
        limit: int = 200,
        *,
        mention_query: str | None = None,
        topic_id: int = 0,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "@type": "getSupergroupMembers",
            "supergroup_id": supergroup_id,
            "offset": offset,
            "limit": limit,
        }
        if mention_query is not None:
            topic_obj: dict[str, Any] | None = (
                {"@type": "messageTopicForum", "forum_topic_id": int(topic_id)}
                if topic_id > 0
                else None
            )
            payload["filter"] = {
                "@type": "supergroupMembersFilterMention",
                "query": mention_query,
                "topic_id": topic_obj,
            }
        res = await self._gateway.request(payload)
        return list(res.get("members", []))

    @staticmethod
    def build_mention_candidate(user: dict[str, Any], user_id: int | None = None) -> dict[str, Any] | None:
        """Format a TDLib user object into an autocomplete mention candidate."""
        uid = int(user.get("id", 0) or user_id or 0)
        if uid <= 0:
            return None
        if user.get("type", {}).get("@type") == "userTypeDeleted":
            return None
        first = str(user.get("first_name", "") or "").strip()
        last = str(user.get("last_name", "") or "").strip()
        name = " ".join(p for p in (first, last) if p).strip()
        usernames = user.get("usernames") or {}
        username = str(usernames.get("editable_username", "") or "").strip()
        if not username:
            active = usernames.get("active_usernames") or []
            if active:
                username = str(active[0]).strip()
        if not name:
            name = username or f"User {uid}"
        label = f"{name} (@{username})" if username else name
        insert_text = f"@{username} " if username else f"{name} "
        return {
            "user_id": uid,
            "name": name,
            "username": username,
            "label": label,
            "insert_text": insert_text,
            "needs_entity": not bool(username),
        }

    async def search_mention_candidates(
        self,
        chat_id: int,
        query: str = "",
        *,
        topic_id: int = 0,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Return mention autocomplete candidates for *chat_id* matching *query*."""
        chat = self._client.chats.get(chat_id, {})
        ctype = chat.get("type", {})
        tname = ctype.get("@type", "")
        my_id = int(getattr(self._client, "my_user_id", 0) or 0)
        q = query.strip().lower()
        user_ids: list[int] = []

        if tname == "chatTypeSupergroup":
            sg_id = int(ctype.get("supergroup_id", 0))
            if sg_id:
                try:
                    members = await self.get_supergroup_members(
                        sg_id,
                        offset=0,
                        limit=limit,
                        mention_query=query.strip(),
                        topic_id=topic_id,
                    )
                except Exception:
                    members = await self.get_supergroup_members(sg_id, offset=0, limit=50)
                for m in members:
                    mid = m.get("member_id") or {}
                    if mid.get("@type") == "messageSenderUser":
                        user_ids.append(int(mid.get("user_id", 0)))
        elif tname == "chatTypeBasicGroup":
            bg_id = int(ctype.get("basic_group_id", 0))
            if bg_id:
                full = await self.get_basic_group_full_info(bg_id)
                for m in full.get("members", ()):
                    mid = m.get("member_id") or {}
                    if mid.get("@type") == "messageSenderUser":
                        user_ids.append(int(mid.get("user_id", 0)))
        elif tname == "chatTypePrivate":
            uid = int(ctype.get("user_id", 0))
            if uid:
                user_ids.append(uid)

        candidates: list[dict[str, Any]] = []
        seen: set[int] = set()
        for uid in user_ids:
            if uid <= 0 or uid == my_id or uid in seen:
                continue
            user = self._client.users.get(uid)
            if not user:
                continue
            cand = self.build_mention_candidate(user, uid)
            if cand is None:
                continue
            if q and q not in cand["name"].lower() and q not in cand["username"].lower():
                continue
            seen.add(uid)
            candidates.append(cand)
            if len(candidates) >= limit:
                break
        return candidates

    async def set_chat_notification_settings(self, chat_id: int, mute_for: int) -> None:
        """Mute (seconds > 0) or unmute (0) a specific chat."""
        existing = dict((self._client.chats.get(chat_id) or {}).get("notification_settings") or {})
        settings = {
            "@type": "chatNotificationSettings",
            "use_default_mute_for": False,
            "mute_for": int(mute_for),
            "use_default_sound": bool(existing.get("use_default_sound", True)),
            "sound_id": int(existing.get("sound_id", 0) or 0),
            "use_default_show_preview": bool(existing.get("use_default_show_preview", True)),
            "show_preview": bool(existing.get("show_preview", False)),
            "use_default_mute_stories": bool(existing.get("use_default_mute_stories", True)),
            "mute_stories": bool(existing.get("mute_stories", False)),
            "use_default_story_sound": bool(existing.get("use_default_story_sound", True)),
            "story_sound_id": int(existing.get("story_sound_id", 0) or 0),
            "use_default_show_story_poster": bool(
                existing.get("use_default_show_story_poster", True)
            ),
            "show_story_poster": bool(existing.get("show_story_poster", False)),
            "use_default_disable_pinned_message_notifications": bool(
                existing.get("use_default_disable_pinned_message_notifications", True)
            ),
            "disable_pinned_message_notifications": bool(
                existing.get("disable_pinned_message_notifications", False)
            ),
            "use_default_disable_mention_notifications": bool(
                existing.get("use_default_disable_mention_notifications", True)
            ),
            "disable_mention_notifications": bool(
                existing.get("disable_mention_notifications", False)
            ),
        }
        await self._gateway.request(
            {
                "@type": "setChatNotificationSettings",
                "chat_id": chat_id,
                "notification_settings": settings,
            }
        )
        if chat_id in self._client.chats:
            self._client.chats[chat_id]["notification_settings"] = settings

    async def get_basic_group_full_info(self, basic_group_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "getBasicGroupFullInfo", "basic_group_id": basic_group_id}
        )

    async def get_common_groups(
        self,
        user_id: int,
        offset_chat_id: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "getGroupsInCommon",
                "user_id": user_id,
                "offset_chat_id": offset_chat_id,
                "limit": limit,
            }
        )
        return [
            self._client.chats[cid]
            for cid in res.get("chat_ids", [])
            if cid in self._client.chats
        ]

    # --- Contacts & Telegram Support ---

    async def get_contacts(self) -> list[dict[str, Any]]:
        res = await self._gateway.request({"@type": "getContacts"})
        return [
            self._client.users[uid]
            for uid in res.get("user_ids", [])
            if uid in self._client.users
        ]

    async def add_contact(self, phone_number: str, first_name: str, last_name: str = "") -> None:
        """Add a contact from a phone number.

        TDLib cannot add someone from a number alone: ``importContacts`` uploads
        the number and resolves it to a Telegram user, then ``addContact`` links
        that user id. The old code sent a bare ``addContact`` with no user id.
        """
        imported = {
            "@type": "importedContact",
            "phone_number": phone_number.strip(),
            "first_name": first_name.strip(),
            "last_name": last_name.strip(),
            "note": None,
        }
        res = await self._gateway.request({"@type": "importContacts", "contacts": [imported]})
        for raw_id in res.get("user_ids", ()):
            user_id = int(raw_id)
            if user_id == 0:
                continue
            await self._gateway.request(
                {
                    "@type": "addContact",
                    "user_id": user_id,
                    "contact": imported,
                    "share_phone_number": False,
                }
            )

    async def remove_contacts(self, user_ids: list[int]) -> None:
        await self._gateway.request({"@type": "removeContacts", "user_ids": user_ids})

    async def block_user(self, user_id: int, block: bool = True) -> None:
        await self._gateway.request(
            {
                "@type": "setMessageSenderBlockList",
                "sender_id": {"@type": "messageSenderUser", "user_id": user_id},
                "block_list": {"@type": "blockListMain"} if block else None,
            }
        )

    async def get_support_user(self) -> dict[str, Any]:
        """Return Telegram's official Support user/chat for direct help."""
        return await self._gateway.request({"@type": "getSupportUser"})

    def can_start_or_join_call(self, chat_id: int) -> bool:
        """Check TDLib permissions/state to determine if audio calls are allowed in this chat."""
        chat = self._client.chats.get(chat_id, {})
        ctype = chat.get("type", {})
        ctype_name = ctype.get("@type", "")

        if ctype_name == "chatTypePrivate":
            uid = int(ctype.get("user_id", 0))
            user = self._client.users.get(uid, {})
            if user.get("type", {}).get("@type") == "userTypeBot":
                return False
            return True

        if ctype_name == "chatTypeSecret":
            return False

        # Basic group, supergroup, or channel: allow only if an active voice chat exists
        # or the user has permission to manage/start voice chats.
        video_chat = chat.get("video_chat", {})
        if int(video_chat.get("group_call_id", 0)) != 0:
            return True
        perms = chat.get("permissions", {})
        if ctype_name == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
            status = sg.get("status", {}).get("@type", "")
            if status == "chatMemberStatusCreator":
                return True
            if status == "chatMemberStatusAdministrator":
                return bool(sg["status"].get("rights", {}).get("can_manage_video_chats", False))
            if sg.get("is_channel"):
                return False
        return bool(perms.get("can_manage_video_chats", False))
