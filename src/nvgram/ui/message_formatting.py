"""Shared human-readable message and media formatting helpers (screen-reader friendly)."""

from __future__ import annotations

import re
from typing import Any


def format_duration(seconds: int) -> str:
    """Format a duration in seconds as a concise human-readable string."""
    mins, secs = divmod(max(0, seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h {mins}m {secs}s"
    if mins:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def format_call_summary(content: dict[str, Any], *, is_outgoing: bool) -> str:
    """Format a TDLib ``messageCall`` content object without bracketed tags."""
    kind = "Video Call" if content.get("is_video") else "Voice Call"
    direction = "Outgoing" if is_outgoing else "Incoming"
    discard = (content.get("discard_reason") or {}).get("@type", "")
    duration = int(content.get("duration", 0))
    if discard == "callDiscardReasonMissed":
        return f"Missed {kind}"
    if discard == "callDiscardReasonDeclined":
        return f"Declined {kind}"
    if duration > 0:
        return f"{direction} {kind}, {format_duration(duration)}"
    return f"{direction} {kind}"


def _caption(content: dict[str, Any]) -> str:
    return str((content.get("caption") or {}).get("text", "")).strip()


def _humanize_type(ctype: str) -> str:
    if not ctype:
        return "Message"
    name = ctype.removeprefix("message")
    if not name:
        return "Message"
    return re.sub(r"(?<!^)([A-Z])", r" \1", name).strip()


def _resolve_user_name(user_id: int, client: Any) -> str:
    if client is not None and hasattr(client, "users"):
        user = client.users.get(user_id, {})
        first = str(user.get("first_name", "")).strip()
        last = str(user.get("last_name", "")).strip()
        full = f"{first} {last}".strip()
        if full:
            return full
    return f"User {user_id}"


def format_message_body(msg: dict[str, Any], *, client: Any = None) -> str:
    """Format a TDLib message's main content cleanly with no square-bracket tags."""
    content = msg.get("content") or {}
    ctype = str(content.get("@type", ""))
    match ctype:
        case "messageText":
            return str((content.get("text") or {}).get("text", ""))
        case "messageVoiceNote":
            dur = int((content.get("voice_note") or {}).get("duration", 0))
            cap = _caption(content)
            base = f"Voice message, {format_duration(dur)}" if dur else "Voice message"
            return f"{base}: {cap}" if cap else base
        case "messageVideoNote":
            dur = int((content.get("video_note") or {}).get("duration", 0))
            return f"Video message, {format_duration(dur)}" if dur else "Video message"
        case "messageDice":
            value = content.get("value") or "rolling"
            return f"Dice {content.get('emoji', '')} — {value}"
        case "messageCall":
            return format_call_summary(content, is_outgoing=bool(msg.get("is_outgoing", False)))
        case "messagePhoto":
            cap = _caption(content)
            return f"Photo: {cap}" if cap else "Photo"
        case "messageVideo":
            cap = _caption(content)
            video = content.get("video") or {}
            name = str(video.get("file_name", "")).strip()
            dur = int(video.get("duration", 0))
            if name and cap:
                return f"Video: {name}: {cap}"
            if cap:
                return f"Video: {cap}"
            if name:
                return f"Video: {name}"
            return f"Video, {format_duration(dur)}" if dur else "Video"
        case "messageDocument":
            doc = content.get("document") or {}
            name = str(doc.get("file_name", "")).strip()
            cap = _caption(content)
            if name and cap:
                return f"File: {name}: {cap}"
            if name:
                return f"File: {name}"
            if cap:
                return f"File: {cap}"
            return "File"
        case "messageAudio":
            audio = content.get("audio") or {}
            title = str(audio.get("title") or audio.get("file_name") or "").strip()
            performer = str(audio.get("performer", "")).strip()
            cap = _caption(content)
            if performer and title:
                base = f"Audio: {performer} - {title}"
            elif title:
                base = f"Audio: {title}"
            else:
                base = "Audio"
            return f"{base}: {cap}" if cap else base
        case "messageSticker":
            emoji = str((content.get("sticker") or {}).get("emoji", "")).strip()
            return f"Sticker {emoji}".strip()
        case "messageAnimation":
            cap = _caption(content)
            return f"GIF: {cap}" if cap else "GIF"
        case "messagePoll":
            q = str(((content.get("poll") or {}).get("question") or {}).get("text", "")).strip()
            return f"Poll: {q}" if q else "Poll"
        case "messageLocation":
            return "Location"
        case "messageVenue":
            title = str((content.get("venue") or {}).get("title", "")).strip()
            return f"Venue: {title}" if title else "Venue"
        case "messageContact":
            contact = content.get("contact") or {}
            name = f"{contact.get('first_name', '')} {contact.get('last_name', '')}".strip()
            return f"Contact: {name}" if name else "Contact"
        case "messagePinMessage":
            return "Pinned a message"
        case "messageChatAddMembers":
            member_ids = [int(uid) for uid in content.get("member_user_ids", ())]
            sender_uid = int((msg.get("sender_id") or {}).get("user_id", 0))
            if member_ids and member_ids == [sender_uid]:
                return "Joined the group"
            if member_ids:
                names = [_resolve_user_name(uid, client) for uid in member_ids]
                return f"Added {', '.join(names)}"
            return "Added members"
        case "messageChatDeleteMember":
            uid = int(content.get("user_id", 0))
            sender_uid = int((msg.get("sender_id") or {}).get("user_id", 0))
            if not uid or uid == sender_uid:
                return "Left the group"
            return f"Removed {_resolve_user_name(uid, client)}"
        case "messageChatJoinByLink":
            return "Joined via invite link"
        case "messageChatChangeTitle":
            title = str(content.get("title", "")).strip()
            return f"Changed title to {title}" if title else "Changed title"
        case "messageVideoChatStarted":
            return "Started a voice chat"
        case "messageVideoChatEnded":
            return "Ended the voice chat"
        case _:
            return _humanize_type(ctype)


def resolve_sender_name(msg: dict[str, Any], client: Any) -> str:
    """Resolve the display name of a message's sender from ClientService caches."""
    sender = msg.get("sender_id") or {}
    stype = sender.get("@type")
    if stype == "messageSenderUser":
        uid = int(sender.get("user_id", 0))
        user = client.users.get(uid, {}) if hasattr(client, "users") else {}
        first = str(user.get("first_name", "")).strip()
        last = str(user.get("last_name", "")).strip()
        full = f"{first} {last}".strip()
        return full or f"User {uid}"
    if stype == "messageSenderChat":
        cid = int(sender.get("chat_id", 0))
        chat = client.chats.get(cid, {}) if hasattr(client, "chats") else {}
        return str(chat.get("title", "")).strip() or f"Chat {cid}"
    return "Unknown"


def format_chat_last_message(
    msg: dict[str, Any] | None,
    client: Any,
    *,
    chat: dict[str, Any] | None = None,
    max_len: int = 80,
) -> str:
    """Format a chat's last message preview with its author name."""
    preview = format_message_preview(msg, max_len=max_len)
    if not preview or not msg:
        return ""
    sender = msg.get("sender_id") or {}
    # In channels, posts are sent by the channel itself; don't repeat the channel title.
    if (
        chat is not None
        and sender.get("@type") == "messageSenderChat"
        and int(sender.get("chat_id", 0)) == int(chat.get("id", 0))
    ):
        return preview
    if msg.get("is_outgoing"):
        author = "You"
    else:
        author = resolve_sender_name(msg, client)
    return f"{author}: {preview}"


def format_message_preview(msg: dict[str, Any] | None, *, max_len: int = 80) -> str:
    """Single-line, truncated summary of a TDLib message for lists and reply snippets."""
    if not msg:
        return ""
    raw = format_message_body(msg)
    collapsed = " ".join(raw.split())
    if not collapsed:
        return "Message"
    if max_len > 0 and len(collapsed) > max_len:
        return f"{collapsed[: max_len - 3].rstrip()}..."
    return collapsed
