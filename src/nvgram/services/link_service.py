"""Telegram URL parsing (t.me, telegram.me, telegram.dog, tg://) and deep-link navigation."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

from nvgram.core.event_bus import EventBus
from nvgram.core.events import SpeechAnnounceRequested
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService

logger = logging.getLogger(__name__)

_TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog", "www.t.me", "www.telegram.me", "www.telegram.dog"})
_RESERVED_PATHS = frozenset(
    {
        "addemoji",
        "addlist",
        "addstickers",
        "addtheme",
        "bg",
        "boost",
        "confirmphone",
        "giftcode",
        "iv",
        "login",
        "proxy",
        "setlanguage",
        "share",
        "socks",
    }
)

_TG_URL_RE = re.compile(
    r"^(?:tg://|(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/)",
    re.IGNORECASE,
)


def is_telegram_url(url: str) -> bool:
    """Return True if *url* is a Telegram web link (t.me/...) or tg:// URI."""
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return False
    return bool(_TG_URL_RE.match(cleaned))


@dataclass(slots=True, frozen=True)
class ParsedTelegramLink:
    """Structured representation of a Telegram URL or tg:// URI."""

    kind: str
    raw_url: str
    canonical_url: str
    username: str = ""
    chat_id: int = 0
    channel_id: int = 0
    user_id: int = 0
    post_id: int = 0
    thread_id: int = 0
    invite_hash: str = ""
    start_param: str = ""


@dataclass(slots=True, frozen=True)
class LinkResolution:
    """Result of resolving a Telegram link via TDLib."""

    action: str  # "open_chat" | "invite_preview" | "open_settings" | "open_contacts" | "unsupported" | "error"
    chat_id: int = 0
    message_id: int = 0
    message_thread_id: int = 0
    message: str = ""
    chat_title: str = ""
    member_count: int = 0
    is_channel: bool = False


def _safe_int(value: str | None, default: int = 0) -> int:
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _first_param(qs: dict[str, list[str]], *keys: str) -> str:
    for key in keys:
        vals = qs.get(key)
        if vals and vals[0]:
            return vals[0]
    return ""


def parse_telegram_url(url: str) -> ParsedTelegramLink | None:
    """Parse a t.me/telegram.me/telegram.dog URL or tg:// URI into a structured target."""
    raw = url.strip()
    if not raw or not is_telegram_url(raw):
        return None

    lowered = raw.lower()
    if lowered.startswith("tg://"):
        return _parse_tg_scheme(raw)

    normalized = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host not in _TELEGRAM_HOSTS:
        return None

    canonical = f"https://t.me{parsed.path}"
    if parsed.query:
        canonical = f"{canonical}?{parsed.query}"

    segments = [seg for seg in parsed.path.split("/") if seg]
    qs = parse_qs(parsed.query)

    if not segments:
        return ParsedTelegramLink(kind="unknown", raw_url=raw, canonical_url=canonical)

    # Strip /s/ web-preview prefix (e.g. t.me/s/durov/123)
    if segments[0].lower() == "s" and len(segments) >= 2:
        segments = segments[1:]

    first = segments[0]

    # Invite links: t.me/+hash or t.me/joinchat/hash
    if first.startswith("+") and len(first) > 1:
        invite_hash = first[1:]
        return ParsedTelegramLink(
            kind="invite",
            raw_url=raw,
            canonical_url=canonical,
            invite_hash=invite_hash,
        )
    if first.lower() == "joinchat" and len(segments) >= 2:
        return ParsedTelegramLink(
            kind="invite",
            raw_url=raw,
            canonical_url=canonical,
            invite_hash=segments[1],
        )

    # Private channel/supergroup links: t.me/c/<channel_id>[/<thread_id>]/<post_id>
    if first.lower() == "c" and len(segments) >= 2 and segments[1].isdigit():
        channel_id = int(segments[1])
        chat_id = -1000000000000 - channel_id if channel_id > 0 else 0
        post_id = 0
        thread_id = _safe_int(_first_param(qs, "thread", "topic"))
        if len(segments) == 3 and segments[2].isdigit():
            post_id = int(segments[2])
        elif len(segments) >= 4 and segments[2].isdigit() and segments[3].isdigit():
            thread_id = int(segments[2])
            post_id = int(segments[3])
        return ParsedTelegramLink(
            kind="private_post",
            raw_url=raw,
            canonical_url=canonical,
            chat_id=chat_id,
            channel_id=channel_id,
            post_id=post_id,
            thread_id=thread_id,
        )

    if first.lower() in _RESERVED_PATHS:
        return ParsedTelegramLink(kind="unsupported", raw_url=raw, canonical_url=canonical)

    # Public username / channel / group / bot links
    username = first.lstrip("@")
    post_id = _safe_int(_first_param(qs, "post"))
    thread_id = _safe_int(_first_param(qs, "thread", "topic"))
    start_param = _first_param(qs, "start", "startgroup", "startchannel")

    if len(segments) == 2 and segments[1].isdigit():
        post_id = int(segments[1])
    elif len(segments) >= 3 and segments[1].isdigit() and segments[2].isdigit():
        thread_id = int(segments[1])
        post_id = int(segments[2])

    return ParsedTelegramLink(
        kind="public_link",
        raw_url=raw,
        canonical_url=canonical,
        username=username,
        post_id=post_id,
        thread_id=thread_id,
        start_param=start_param,
    )


def _parse_tg_scheme(raw: str) -> ParsedTelegramLink:
    parsed = urlparse(raw)
    action = (parsed.netloc or parsed.path.lstrip("/")).lower()
    qs = parse_qs(parsed.query)

    if action == "resolve":
        username = _first_param(qs, "domain", "username").lstrip("@")
        post_id = _safe_int(_first_param(qs, "post"))
        thread_id = _safe_int(_first_param(qs, "thread", "topic"))
        start_param = _first_param(qs, "start", "startgroup", "startchannel")
        canonical = f"https://t.me/{username}" if username else raw
        if thread_id and post_id:
            canonical = f"{canonical}/{thread_id}/{post_id}"
        elif post_id:
            canonical = f"{canonical}/{post_id}"
        return ParsedTelegramLink(
            kind="public_link" if username else "unknown",
            raw_url=raw,
            canonical_url=canonical,
            username=username,
            post_id=post_id,
            thread_id=thread_id,
            start_param=start_param,
        )

    if action == "privatepost":
        channel_id = _safe_int(_first_param(qs, "channel"))
        chat_id = -1000000000000 - channel_id if channel_id > 0 else 0
        post_id = _safe_int(_first_param(qs, "post"))
        thread_id = _safe_int(_first_param(qs, "thread", "topic"))
        canonical = f"https://t.me/c/{channel_id}"
        if thread_id and post_id:
            canonical = f"{canonical}/{thread_id}/{post_id}"
        elif post_id:
            canonical = f"{canonical}/{post_id}"
        return ParsedTelegramLink(
            kind="private_post",
            raw_url=raw,
            canonical_url=canonical,
            chat_id=chat_id,
            channel_id=channel_id,
            post_id=post_id,
            thread_id=thread_id,
        )

    if action == "join":
        invite_hash = _first_param(qs, "invite")
        canonical = f"https://t.me/+{invite_hash}" if invite_hash else raw
        return ParsedTelegramLink(
            kind="invite" if invite_hash else "unknown",
            raw_url=raw,
            canonical_url=canonical,
            invite_hash=invite_hash,
        )

    if action == "user":
        user_id = _safe_int(_first_param(qs, "id"))
        return ParsedTelegramLink(
            kind="user" if user_id > 0 else "unknown",
            raw_url=raw,
            canonical_url=raw,
            user_id=user_id,
        )

    if action == "openmessage":
        user_id = _safe_int(_first_param(qs, "user_id"))
        chat_id = _safe_int(_first_param(qs, "chat_id"))
        post_id = _safe_int(_first_param(qs, "message_id", "post"))
        return ParsedTelegramLink(
            kind="open_message" if (user_id or chat_id) else "unknown",
            raw_url=raw,
            canonical_url=raw,
            user_id=user_id,
            chat_id=chat_id,
            post_id=post_id,
        )

    if action == "settings":
        return ParsedTelegramLink(kind="settings", raw_url=raw, canonical_url=raw)

    if action == "contacts":
        return ParsedTelegramLink(kind="contacts", raw_url=raw, canonical_url=raw)

    if action in ("saved", "savedmessages"):
        return ParsedTelegramLink(kind="saved_messages", raw_url=raw, canonical_url=raw)

    return ParsedTelegramLink(kind="unsupported", raw_url=raw, canonical_url=raw)


def server_to_tdlib_message_id(server_message_id: int) -> int:
    """Convert a Telegram server message ID (from t.me links) to a TDLib local message ID."""
    if server_message_id <= 0:
        return 0
    return server_message_id << 20


class LinkService:
    """Resolves Telegram links (t.me, tg://) to in-app navigation targets via TDLib."""

    def __init__(
        self,
        gateway: TDLibGateway,
        bus: EventBus,
        client: ClientService,
        chat_svc: ChatService,
    ) -> None:
        self._gateway = gateway
        self._bus = bus
        self._client = client
        self._chat_svc = chat_svc

    async def resolve(self, url: str) -> LinkResolution:
        """Resolve *url* into a LinkResolution for in-app navigation."""
        parsed = parse_telegram_url(url)
        if parsed is None:
            return LinkResolution(action="unsupported", message=f"Not a Telegram link: {url}")

        try:
            if parsed.kind == "settings":
                return LinkResolution(action="open_settings")
            if parsed.kind == "contacts":
                return LinkResolution(action="open_contacts")
            if parsed.kind == "saved_messages":
                chat = await self._chat_svc.get_saved_messages_chat()
                cid = int(chat.get("id", 0))
                if cid:
                    return LinkResolution(action="open_chat", chat_id=cid)
                return LinkResolution(action="error", message="Could not open Saved Messages.")

            if parsed.kind == "invite":
                return await self._resolve_invite(parsed)

            if parsed.kind == "user":
                chat = await self._chat_svc.open_or_create_private_chat(parsed.user_id)
                cid = int(chat.get("id", 0))
                if cid:
                    return LinkResolution(action="open_chat", chat_id=cid)
                return LinkResolution(action="error", message="User not found.")

            if parsed.kind == "open_message":
                return await self._resolve_open_message(parsed)

            if parsed.kind in ("private_post", "public_link"):
                return await self._resolve_chat_or_post(parsed)

            return LinkResolution(
                action="unsupported",
                message=f"This Telegram link type is not supported in-app: {url}",
            )
        except Exception as err:
            logger.warning("Failed to resolve Telegram link %r: %s", url, err)
            return LinkResolution(action="error", message=str(err))

    async def _resolve_invite(self, parsed: ParsedTelegramLink) -> LinkResolution:
        info = await self._chat_svc.check_invite_link(parsed.canonical_url)
        cid = int(info.get("chat_id", 0))
        if cid != 0:
            await self._ensure_chat_loaded(cid)
            return LinkResolution(action="open_chat", chat_id=cid)
        title = str(info.get("title", "Group"))
        member_count = int(info.get("member_count", 0))
        itype = info.get("type", {}).get("@type", "")
        is_channel = itype == "inviteLinkChatTypeChannel"
        return LinkResolution(
            action="invite_preview",
            message=parsed.canonical_url,
            chat_title=title,
            member_count=member_count,
            is_channel=is_channel,
        )

    async def _resolve_open_message(self, parsed: ParsedTelegramLink) -> LinkResolution:
        cid = parsed.chat_id
        if cid == 0 and parsed.user_id > 0:
            chat = await self._chat_svc.open_or_create_private_chat(parsed.user_id)
            cid = int(chat.get("id", 0))
        if cid == 0:
            return LinkResolution(action="error", message="Chat not found for link.")
        await self._ensure_chat_loaded(cid)
        mid = server_to_tdlib_message_id(parsed.post_id)
        return LinkResolution(action="open_chat", chat_id=cid, message_id=mid)

    async def _resolve_chat_or_post(self, parsed: ParsedTelegramLink) -> LinkResolution:
        if parsed.post_id > 0:
            try:
                info = await self._gateway.request(
                    {"@type": "getMessageLinkInfo", "url": parsed.canonical_url}
                )
                cid = int(info.get("chat_id", 0))
                if cid != 0:
                    await self._ensure_chat_loaded(cid)
                    msg = info.get("message")
                    mid = (
                        int(msg.get("id", 0))
                        if isinstance(msg, dict) and msg.get("id")
                        else server_to_tdlib_message_id(parsed.post_id)
                    )
                    tid = self._extract_thread_id(info, parsed.thread_id)
                    return LinkResolution(
                        action="open_chat",
                        chat_id=cid,
                        message_id=mid,
                        message_thread_id=tid,
                    )
            except Exception as err:
                logger.debug("getMessageLinkInfo fallback for %s: %s", parsed.canonical_url, err)

        if parsed.kind == "private_post" and parsed.chat_id != 0:
            await self._ensure_chat_loaded(parsed.chat_id)
            return LinkResolution(
                action="open_chat",
                chat_id=parsed.chat_id,
                message_id=server_to_tdlib_message_id(parsed.post_id),
                message_thread_id=server_to_tdlib_message_id(parsed.thread_id),
            )

        if parsed.username:
            chat = await self._gateway.request(
                {"@type": "searchPublicChat", "username": parsed.username}
            )
            cid = int(chat.get("id", 0))
            if cid != 0:
                await self._ensure_chat_loaded(cid)
                return LinkResolution(
                    action="open_chat",
                    chat_id=cid,
                    message_id=server_to_tdlib_message_id(parsed.post_id),
                    message_thread_id=server_to_tdlib_message_id(parsed.thread_id),
                )

        return LinkResolution(action="error", message=f"Could not resolve {parsed.raw_url}")

    async def _ensure_chat_loaded(self, chat_id: int) -> None:
        if chat_id != 0 and chat_id not in self._client.chats:
            await self._gateway.request({"@type": "getChat", "chat_id": chat_id})

    @staticmethod
    def _extract_thread_id(info: dict[str, Any], fallback_server_thread_id: int) -> int:
        tid = int(info.get("message_thread_id", 0) or 0)
        if tid:
            return tid
        topic = info.get("topic_id")
        if isinstance(topic, dict) and topic.get("@type") == "messageTopicForum":
            return int(topic.get("forum_topic_id", 0) or 0)
        return server_to_tdlib_message_id(fallback_server_thread_id)

    async def announce_result(self, res: LinkResolution) -> None:
        """Speak an error or status message when a link cannot be opened."""
        if res.message:
            await self._bus.publish(SpeechAnnounceRequested(res.message, True))
