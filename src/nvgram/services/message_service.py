"""Message history, sending, editing, attachments, reactions, polls, scheduling, bots, and search."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nvgram.core.tdlib_gateway import TDLibGateway


REPEAT_DAYS = {0: "Once", 1: "Daily", 7: "Weekly", 14: "Every two weeks", 30: "Every 30 days", 91: "Every 91 days", 182: "Every 182 days", 365: "Every 365 days"}


# A local answer this short is usually TDLib handing back the same in-memory
# run it already returned, not the end of the local window. Asking again from
# the oldest message returned pulls the rest of what is on disk.
_LOCAL_SHORT_RUN = 5


def _message_count(messages: list[Any]) -> int:
    """How many real messages came back; older TDLib builds returned nulls."""
    return sum(1 for message in messages if message)


def _merge_pages(first: list[Any], second: list[Any]) -> list[Any]:
    """Merge two history pages, newest first, without duplicates."""
    seen: set[int] = set()
    merged: list[Any] = []
    for message in [*first, *second]:
        if not message:
            continue
        mid = int(message.get("id", 0) or 0)
        if mid in seen:
            continue
        seen.add(mid)
        merged.append(message)
    merged.sort(key=lambda m: int(m.get("id", 0) or 0), reverse=True)
    return merged


def retryable(message):
    state = message.get("sending_state") or {}
    return bool(state.get("@type") == "messageSendingStateFailed" and state.get("can_retry")
                and not state.get("need_another_reply_quote")
                and not state.get("required_paid_message_star_count"))


SEARCH_TYPES = {
    "All results": "Empty",
    "Photos": "Photo",
    "Videos": "Video",
    "Files": "Document",
    "Audio": "Audio",
    "Voice notes": "VoiceNote",
    "Links": "Url",
}


MAX_MESSAGE_UTF16_UNITS = 4096
SAFE_MESSAGE_UTF16_UNITS = 4000


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def normalize_message_newlines(text: str) -> str:
    """Normalize CRLF/CR line endings so splitting and TDLib lengths match."""
    if "\r" in text:
        return text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def split_telegram_message(text: str, max_units: int = SAFE_MESSAGE_UTF16_UNITS) -> list[str]:
    """Split *text* into chunks that fit within Telegram's UTF-16 message limit."""
    text = normalize_message_newlines(text)
    if max_units < 1:
        max_units = SAFE_MESSAGE_UTF16_UNITS
    if not text or _utf16_len(text) <= max_units:
        return [text] if text else []

    chunks: list[str] = []
    remaining = text
    while remaining:
        if _utf16_len(remaining) <= max_units:
            tail = remaining.strip()
            if tail:
                chunks.append(tail)
            break

        # Find the longest prefix whose UTF-16 length stays within max_units.
        units = 0
        limit = 0
        for idx, ch in enumerate(remaining):
            ch_units = 2 if ord(ch) > 0xFFFF else 1
            if units + ch_units > max_units:
                break
            units += ch_units
            limit = idx + 1

        if limit <= 0:
            # Ensure forward progress even for pathological max_units == 1 + astral char.
            limit = 1

        # Prefer splitting at paragraph, line, sentence, or word boundaries.
        window = remaining[:limit]
        split_at = -1
        for sep in ("\n\n", "\n", ". ", " "):
            pos = window.rfind(sep)
            if pos >= limit // 3:
                split_at = pos + (1 if sep == ". " else 0)
                break
        if split_at <= 0:
            split_at = limit

        part = remaining[:split_at].rstrip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].lstrip()
    return chunks


class MessageService:
    """Handles all message operations including attachments, threads, bots, polls, and search."""

    def __init__(self, gateway: TDLibGateway) -> None:
        self._gateway = gateway

    async def get_chat_history(
        self,
        chat_id: int,
        from_message_id: int = 0,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return a page of history, from the local database first.

        TDLib keeps a message database, so the page is usually already on disk
        and does not need the network at all. When the local answer is short,
        the same request is repeated once with only_local false to let TDLib
        fetch the rest. Never more than one network attempt per page.
        """
        local = await self._history_page(
            chat_id, from_message_id, offset, limit, only_local=True
        )
        if 0 < _message_count(local) < _LOCAL_SHORT_RUN:
            local = _merge_pages(
                local,
                await self._history_page(
                    chat_id,
                    int(local[-1].get("id", 0) or 0),
                    0,
                    limit,
                    only_local=True,
                ),
            )
        if _message_count(local) >= limit:
            return local
        # Short locally: ask once more, and take whatever comes back, even if
        # that is still short, rather than raising on a page we cannot fill.
        return await self._history_page(
            chat_id, from_message_id, offset, limit, only_local=False
        )

    async def _history_page(
        self,
        chat_id: int,
        from_message_id: int,
        offset: int,
        limit: int,
        *,
        only_local: bool,
    ) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "getChatHistory",
                "chat_id": chat_id,
                "from_message_id": from_message_id,
                "offset": offset,
                "limit": limit,
                "only_local": only_local,
            },
            # A local read cannot be rate limited; only the network half retries.
            retry_flood_wait=not only_local,
        )
        return list(res.get("messages", []))

    @staticmethod
    def _topic(topic_id: int) -> dict[str, Any] | None:
        """TDLib addresses a forum topic with a MessageTopic object."""
        if topic_id <= 0:
            return None
        return {"@type": "messageTopicForum", "forum_topic_id": int(topic_id)}

    @staticmethod
    def _build_send_options(
        schedule_date: int = 0, disable_notification: bool = False
    ) -> dict[str, Any] | None:
        if not disable_notification and schedule_date <= 0:
            return None
        opts: dict[str, Any] = {
            "@type": "messageSendOptions",
            "disable_notification": disable_notification,
        }
        if schedule_date > 0:
            opts["scheduling_state"] = {
                "@type": "messageSchedulingStateSendAtDate",
                "send_date": schedule_date,
            }
        return opts

    async def send_text(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int = 0,
        reply_quote_text: str = "",
        message_thread_id: int = 0,
        schedule_date: int = 0,
        disable_notification: bool = False,
        entities: list[dict[str, Any]] | None = None,
        when_online: bool = False,
        repeat_days: int = 0,
        preview: str = "auto",
    ) -> dict[str, Any]:
        formatted: dict[str, Any] = {"@type": "formattedText", "text": text}
        if entities:
            formatted["entities"] = entities
        payload: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "input_message_content": {
                "@type": "inputMessageText",
                "text": formatted,
            },
        }
        if reply_to_message_id:
            reply_to: dict[str, Any] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
            if reply_quote_text:
                reply_to["quote"] = {
                    "@type": "inputTextQuote",
                    "text": {"@type": "formattedText", "text": reply_quote_text},
                    "position": 0,
                }
            payload["reply_to"] = reply_to
        if preview not in ("auto", "off", "above", "small", "large"):
            raise ValueError("Unknown link preview option")
        if preview != "auto":
            payload["input_message_content"]["link_preview_options"] = {
                "@type": "linkPreviewOptions", "is_disabled": preview == "off",
                "show_above_text": preview == "above", "url": "",
                "force_small_media": preview == "small", "force_large_media": preview == "large"
            }
        if repeat_days not in REPEAT_DAYS or (repeat_days and schedule_date <= 0):
            raise ValueError("Choose a supported interval and a first delivery time")
        if schedule_date and when_online:
            raise ValueError("Choose a date or online delivery.")
        opts = self._build_send_options(schedule_date, disable_notification)
        if when_online:
            opts = {"@type": "messageSendOptions", "disable_notification": disable_notification,
                    "scheduling_state": {"@type": "messageSchedulingStateSendWhenOnline"}}
        if repeat_days:
            opts["scheduling_state"]["repeat_period"] = repeat_days * 86400
        if opts:
            payload["options"] = opts
        return await self._gateway.request(payload)

    async def send_dice(self, chat_id: int, emoji: str, thread: int = 0):
        return await self._gateway.request({
            "@type": "sendMessage", "chat_id": chat_id, "topic_id": self._topic(thread),
            "input_message_content": {"@type": "inputMessageDice", "emoji": emoji, "clear_draft": False}
        })

    @staticmethod
    def _wrap_media_content(
        media_kind: str, input_file: dict[str, Any], caption: str = ""
    ) -> dict[str, Any]:
        """Build TDLib InputMessageContent with the required nested input* wrapper."""
        cap_obj = {"@type": "formattedText", "text": caption}
        match media_kind:
            case "photo":
                return {
                    "@type": "inputMessagePhoto",
                    "photo": {"@type": "inputPhoto", "photo": input_file},
                    "caption": cap_obj,
                }
            case "video":
                return {
                    "@type": "inputMessageVideo",
                    "video": {"@type": "inputVideo", "video": input_file},
                    "caption": cap_obj,
                }
            case "audio":
                return {
                    "@type": "inputMessageAudio",
                    "audio": {"@type": "inputAudio", "audio": input_file},
                    "caption": cap_obj,
                }
            case "animation":
                return {
                    "@type": "inputMessageAnimation",
                    "animation": {"@type": "inputAnimation", "animation": input_file},
                    "caption": cap_obj,
                }
            case _:
                return {
                    "@type": "inputMessageDocument",
                    "document": {"@type": "inputDocument", "document": input_file},
                    "caption": cap_obj,
                }

    async def _send_media_file(
        self,
        chat_id: int,
        file_path: str,
        media_kind: str,
        *,
        caption: str = "",
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
        schedule_date: int = 0,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        path_obj = Path(file_path).resolve()
        if not path_obj.is_file():
            raise FileNotFoundError(f"File not found: {path_obj}")
        input_file = {"@type": "inputFileLocal", "path": str(path_obj)}
        content = self._wrap_media_content(media_kind, input_file, caption)

        payload: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "input_message_content": content,
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        if opts := self._build_send_options(schedule_date, disable_notification):
            payload["options"] = opts
        return await self._gateway.request(payload)

    async def send_photo(self, chat_id: int, file_path: str, caption: str = "", **kw: Any) -> dict[str, Any]:
        return await self._send_media_file(chat_id, file_path, "photo", caption=caption, **kw)

    async def send_video(self, chat_id: int, file_path: str, caption: str = "", **kw: Any) -> dict[str, Any]:
        return await self._send_media_file(chat_id, file_path, "video", caption=caption, **kw)

    async def send_audio(self, chat_id: int, file_path: str, caption: str = "", **kw: Any) -> dict[str, Any]:
        return await self._send_media_file(chat_id, file_path, "audio", caption=caption, **kw)

    async def send_document(self, chat_id: int, file_path: str, caption: str = "", **kw: Any) -> dict[str, Any]:
        return await self._send_media_file(chat_id, file_path, "document", caption=caption, **kw)

    async def send_media_album(
        self,
        chat_id: int,
        file_paths: list[str],
        media_kind: str = "photo",
        *,
        caption: str = "",
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
    ) -> dict[str, Any]:
        """Send up to 10 media files grouped as a single Telegram album."""
        contents: list[dict[str, Any]] = []
        for idx, fp in enumerate(file_paths[:10]):
            path_obj = Path(fp).resolve()
            if not path_obj.is_file():
                raise FileNotFoundError(f"File not found: {path_obj}")
            input_file = {"@type": "inputFileLocal", "path": str(path_obj)}
            contents.append(
                self._wrap_media_content(
                    media_kind, input_file, caption if idx == 0 else ""
                )
            )
        payload: dict[str, Any] = {
            "@type": "sendMessageAlbum",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "input_message_contents": contents,
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        return await self._gateway.request(payload)

    async def send_voice_note(
        self,
        chat_id: int,
        file_path: str,
        duration: int,
        *,
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
    ) -> dict[str, Any]:
        path_obj = Path(file_path).resolve()
        if not path_obj.is_file() or path_obj.stat().st_size == 0:
            raise FileNotFoundError(f"Voice note file missing or empty: {path_obj}")
        resolved = str(path_obj)

        payload: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "input_message_content": {
                "@type": "inputMessageVoiceNote",
                "voice_note": {
                    "@type": "inputVoiceNote",
                    "voice_note": {"@type": "inputFileLocal", "path": resolved},
                    "duration": max(1, int(duration)),
                    "waveform": "",
                },
                "caption": {"@type": "formattedText", "text": ""},
            },
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        return await self._gateway.request(payload)

    async def send_poll(
        self,
        chat_id: int,
        question: str,
        options: list[str],
        *,
        is_anonymous: bool = True,
        allows_multiple_answers: bool = False,
        correct_option_id: int | None = None,
        explanation: str = "",
    ) -> dict[str, Any]:
        if correct_option_id is not None:
            poll_type: dict[str, Any] = {
                "@type": "inputPollTypeQuiz",
                "correct_option_ids": [int(correct_option_id)],
                "explanation": {"@type": "formattedText", "text": explanation, "entities": []},
            }
        else:
            poll_type = {"@type": "inputPollTypeRegular"}
        return await self._gateway.request(
            {
                "@type": "sendMessage",
                "chat_id": chat_id,
                "input_message_content": {
                    "@type": "inputMessagePoll",
                    "question": {"@type": "formattedText", "text": question, "entities": []},
                    "options": [
                        {
                            "@type": "inputPollOption",
                            "text": {"@type": "formattedText", "text": opt, "entities": []},
                        }
                        for opt in options
                    ],
                    "is_anonymous": is_anonymous,
                    "allows_multiple_answers": allows_multiple_answers,
                    "type": poll_type,
                },
            }
        )

    async def set_poll_answer(
        self, chat_id: int, message_id: int, option_ids: list[int]
    ) -> None:
        await self._gateway.request(
            {
                "@type": "setPollAnswer",
                "chat_id": chat_id,
                "message_id": message_id,
                "option_ids": option_ids,
            }
        )

    async def stop_poll(self, chat_id: int, message_id: int) -> None:
        await self._gateway.request(
            {"@type": "stopPoll", "chat_id": chat_id, "message_id": message_id}
        )

    async def edit_message_text(self, chat_id: int, message_id: int, text: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "editMessageText",
                "chat_id": chat_id,
                "message_id": message_id,
                "input_message_content": {
                    "@type": "inputMessageText",
                    "text": {"@type": "formattedText", "text": text},
                },
            }
        )

    async def delete_messages(
        self,
        chat_id: int,
        message_ids: list[int],
        revoke: bool = True,
    ) -> None:
        await self._gateway.request(
            {
                "@type": "deleteMessages",
                "chat_id": chat_id,
                "message_ids": message_ids,
                "revoke": revoke,
            }
        )

    async def forward_messages(
        self,
        chat_id: int,
        from_chat_id: int,
        message_ids: list[int],
        *,
        remove_caption: bool = False,
        send_copy: bool = False,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "forwardMessages",
                "chat_id": chat_id,
                "from_chat_id": from_chat_id,
                "message_ids": message_ids,
                "send_copy": send_copy,
                "remove_caption": remove_caption,
            }
        )

    async def get_message_link(
        self,
        chat_id: int,
        message_id: int,
        *,
        in_message_thread: bool = False,
    ) -> str:
        """Fetch a shareable t.me link for a message in a channel or group."""
        res = await self._gateway.request(
            {
                "@type": "getMessageLink",
                "chat_id": chat_id,
                "message_id": message_id,
                "media_timestamp": 0,
                "for_album": False,
                "in_message_thread": in_message_thread,
            }
        )
        return str(res.get("link", ""))

    async def add_reaction(self, chat_id: int, message_id: int, emoji: str) -> None:
        await self._gateway.request(
            {
                "@type": "addMessageReaction",
                "chat_id": chat_id,
                "message_id": message_id,
                "reaction_type": {"@type": "reactionTypeEmoji", "emoji": emoji},
                "is_big": False,
                "update_recent_reactions": True,
            }
        )

    async def remove_reaction(self, chat_id: int, message_id: int, emoji: str) -> None:
        await self._gateway.request(
            {
                "@type": "removeMessageReaction",
                "chat_id": chat_id,
                "message_id": message_id,
                "reaction_type": {"@type": "reactionTypeEmoji", "emoji": emoji},
            }
        )

    async def get_available_reactions(self, chat_id: int, message_id: int) -> list[str]:
        res = await self._gateway.request(
            {
                "@type": "getMessageAvailableReactions",
                "chat_id": chat_id,
                "message_id": message_id,
                "row_size": 8,
            }
        )
        emojis: list[str] = []
        for group_key in ("top_reactions", "recent_reactions", "popular_reactions"):
            for r in res.get(group_key, ()):
                rt = r.get("type", {})
                if rt.get("@type") == "reactionTypeEmoji":
                    em = str(rt.get("emoji", ""))
                    if em and em not in emojis:
                        emojis.append(em)
        return emojis

    async def pin_message(
        self,
        chat_id: int,
        message_id: int,
        disable_notification: bool = False,
    ) -> None:
        await self._gateway.request(
            {
                "@type": "pinChatMessage",
                "chat_id": chat_id,
                "message_id": message_id,
                "disable_notification": disable_notification,
                "only_for_self": False,
            }
        )

    async def search_chat_messages(
        self,
        chat_id: int,
        query: str,
        *,
        from_message_id: int = 0,
        limit: int = 50,
        sender_user_id: int = 0,
        filter_type: str = "searchMessagesFilterEmpty",
    ) -> list[dict[str, Any]]:
        """Search messages inside a specific group, channel, or private chat."""
        payload: dict[str, Any] = {
            "@type": "searchChatMessages",
            "chat_id": chat_id,
            "query": query,
            "from_message_id": from_message_id,
            "offset": 0,
            "limit": limit,
            "filter": {"@type": filter_type},
        }
        if sender_user_id:
            payload["sender_id"] = {"@type": "messageSenderUser", "user_id": sender_user_id}
        res = await self._gateway.request(payload)
        return list(res.get("messages", []))

    async def search_messages_global(self, query: str, limit: int = 30, *, category: str = "All results") -> list[dict[str, Any]]:
        messages, _ = await self.search_messages_page(query, limit, category=category)
        return messages

    async def search_messages_page(
        self, query: str, limit: int = 30, *, category: str = "All results", offset: str = ""
    ) -> tuple[list[dict[str, Any]], str]:
        """Return main-list matches and Telegram's opaque continuation token."""
        res = await self._gateway.request(
            {
                "@type": "searchMessages",
                "chat_list": {"@type": "chatListMain"},
                "query": query,
                "offset": offset,
                "limit": limit,
                "filter": {"@type": "searchMessagesFilter" + SEARCH_TYPES[category]},
                # null = search every chat type.
                "chat_type_filter": None,
                "min_date": 0,
                "max_date": 0,
            }
        )
        return list(res.get("messages", [])), res.get("next_offset") or ""

    async def download_file(self, file_id: int, priority: int = 16) -> dict[str, Any]:
        """Download a TDLib file synchronously (awaits completion) and return the File object."""
        return await self._gateway.request(
            {
                "@type": "downloadFile",
                "file_id": file_id,
                "priority": priority,
                "offset": 0,
                "limit": 0,
                "synchronous": True,
            }
        )

    async def start_download_file(self, file_id: int, priority: int = 16) -> dict[str, Any]:
        """Start an asynchronous TDLib file download so updateFile streams live progress."""
        return await self._gateway.request(
            {
                "@type": "downloadFile",
                "file_id": file_id,
                "priority": priority,
                "offset": 0,
                "limit": 0,
                "synchronous": False,
            }
        )

    async def pause_download(self, file_id: int):
        await self._gateway.request({"@type": "cancelDownloadFile", "file_id": file_id, "only_if_pending": False})

    async def retry_failed(self, chat_id: int, message: dict[str, Any]):
        if not retryable(message) or message.get("chat_id") != chat_id:
            raise ValueError("This message cannot be retried automatically.")
        response = await self._gateway.request({
            "@type": "resendMessages", "chat_id": chat_id, "message_ids": [message["id"]],
            "quote": None, "paid_message_star_count": 0,
        })
        messages = response.get("messages")
        if not messages or not messages[0]:
            raise RuntimeError("Telegram did not accept this retry.")
        return messages[0]

    async def reschedule(self, chat_id: int, message_id: int, timestamp: int):
        if timestamp <= 0:
            raise ValueError("Choose a delivery time.")
        await self._gateway.request({
            "@type": "editMessageSchedulingState", "chat_id": chat_id, "message_id": message_id,
            "scheduling_state": {"@type": "messageSchedulingStateSendAtDate","send_date":timestamp,"repeat_period":0}
        })

    async def delete_file(self, file_id: int) -> None:
        """Delete a downloaded file from TDLib's local cache."""
        await self._gateway.request({"@type": "deleteFile", "file_id": file_id})

    # --- Bots, Inline Keyboards & Inline Queries ---

    async def send_bot_start(
        self, bot_user_id: int, chat_id: int, parameter: str = ""
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "sendBotStartMessage",
                "bot_user_id": bot_user_id,
                "chat_id": chat_id,
                "parameter": parameter,
            }
        )

    async def click_inline_button(
        self, chat_id: int, message_id: int, data_b64: str
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "getCallbackQueryAnswer",
                "chat_id": chat_id,
                "message_id": message_id,
                "payload": {"@type": "callbackQueryPayloadData", "data": data_b64},
            }
        )

    async def get_inline_bot_results(
        self, bot_user_id: int, chat_id: int, query: str, offset: str = ""
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "getInlineQueryResults",
                "bot_user_id": bot_user_id,
                "chat_id": chat_id,
                "query": query,
                "offset": offset,
            }
        )

    async def send_inline_result(
        self,
        chat_id: int,
        query_id: int,
        result_id: str,
        *,
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "@type": "sendInlineQueryResultMessage",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "query_id": query_id,
            "result_id": result_id,
            "hide_via_bot": False,
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        return await self._gateway.request(payload)

    # --- Stickers, Scheduled Messages, Viewers & Formatting ---

    async def get_installed_sticker_sets(self) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {"@type": "getInstalledStickerSets", "sticker_type": {"@type": "stickerTypeRegular"}}
        )
        return list(res.get("sets", []))

    async def search_stickers(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "searchStickers",
                "sticker_type": {"@type": "stickerTypeRegular"},
                "emojis": query,
                "query": query,
                "input_language_codes": ["en"],
                "offset": 0,
                "limit": limit,
            }
        )
        return list(res.get("stickers", []))

    async def send_sticker(
        self, chat_id: int, sticker_file_id: int, *, reply_to_message_id: int = 0
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": {
                "@type": "inputMessageSticker",
                "sticker": {"@type": "inputFileId", "id": sticker_file_id},
            },
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        return await self._gateway.request(payload)

    async def get_scheduled_messages(self, chat_id: int) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {"@type": "getChatScheduledMessages", "chat_id": chat_id}
        )
        return list(res.get("messages", []))

    async def send_scheduled_now(self, chat_id: int, message_id: int) -> None:
        await self._gateway.request(
            {
                "@type": "editMessageSchedulingState",
                "chat_id": chat_id,
                "message_id": message_id,
            }
        )

    async def get_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "getMessage", "chat_id": chat_id, "message_id": message_id}
        )

    async def get_message_thread(self, chat_id: int, message_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "getMessageThread", "chat_id": chat_id, "message_id": message_id}
        )

    async def get_message_viewers(self, chat_id: int, message_id: int) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {"@type": "getMessageViewers", "chat_id": chat_id, "message_id": message_id}
        )
        return list(res.get("viewers", []))

    async def parse_markdown_entities(self, text: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "parseTextEntities",
                "text": text,
                "parse_mode": {"@type": "textParseModeMarkdown", "version": 2},
            }
        )

    async def read_all_chat_mentions(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "readAllChatMentions", "chat_id": chat_id})

    async def read_all_chat_reactions(self, chat_id: int) -> None:
        await self._gateway.request({"@type": "readAllChatReactions", "chat_id": chat_id})

    async def get_saved_animations(self) -> list[dict[str, Any]]:
        res = await self._gateway.request({"@type": "getSavedAnimations"})
        return list(res.get("animations", []))

    async def send_animation(
        self,
        chat_id: int,
        *,
        file_id: int = 0,
        file_path: str = "",
        caption: str = "",
        reply_to_message_id: int = 0,
        message_thread_id: int = 0,
    ) -> dict[str, Any]:
        if file_id > 0:
            anim_file: dict[str, Any] = {"@type": "inputFileId", "id": file_id}
        else:
            path_obj = Path(file_path).resolve()
            if not path_obj.is_file():
                raise FileNotFoundError(f"File not found: {path_obj}")
            anim_file = {"@type": "inputFileLocal", "path": str(path_obj)}
        payload: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "topic_id": self._topic(message_thread_id),
            "input_message_content": self._wrap_media_content(
                "animation", anim_file, caption
            ),
        }
        if reply_to_message_id:
            payload["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to_message_id,
            }
        return await self._gateway.request(payload)
