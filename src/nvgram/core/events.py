"""Immutable, strongly-typed domain events for NVGram."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class AuthStage(StrEnum):
    """High-level authentication stages driven by TDLib."""

    INITIALIZING = "initializing"
    NEED_CREDENTIALS = "need_credentials"
    WAIT_PHONE_NUMBER = "wait_phone_number"
    WAIT_CODE = "wait_code"
    WAIT_PASSWORD = "wait_password"
    WAIT_QR_CONFIRMATION = "wait_qr_confirmation"
    READY = "ready"
    LOGGING_OUT = "logging_out"
    CLOSED = "closed"


class DomainEvent:
    """Marker base class for all events dispatched on the EventBus."""


@dataclass(slots=True, frozen=True)
class RateLimited(DomainEvent):
    """Telegram asked us to wait before trying again.

    ``seconds`` is the wait; 0 means the wait is over, whether the retry
    succeeded or failed, so a "waiting" state can never be left behind.
    """

    seconds: int


@dataclass(slots=True, frozen=True)
class TDLibUpdateEvent(DomainEvent):
    """Raw TDLib update packet decoded into a Python dict."""

    update_type: str
    data: dict[str, Any]


@dataclass(slots=True, frozen=True)
class AuthStateChanged(DomainEvent):
    """Emitted whenever TDLib's authorization state transitions."""

    stage: AuthStage
    hint: str = ""
    code_type: str = ""
    qr_link: str = ""


@dataclass(slots=True, frozen=True)
class AuthErrorEvent(DomainEvent):
    """Emitted when an authentication request fails (invalid phone/OTP/password)."""

    code: int
    message: str


@dataclass(slots=True, frozen=True)
class ConnectionStateChanged(DomainEvent):
    """Emitted when TDLib's network connection state changes."""

    state: str


@dataclass(slots=True, frozen=True)
class UserUpdated(DomainEvent):
    """Emitted when a user object is created or updated in cache."""

    user_id: int
    user: dict[str, Any]


@dataclass(slots=True, frozen=True)
class UserStatusChanged(DomainEvent):
    """Emitted when a user's online/last-seen status changes."""

    user_id: int
    status_text: str


@dataclass(slots=True, frozen=True)
class ChatUpdated(DomainEvent):
    """Emitted when a chat's metadata, title, unread count, or last message updates."""

    chat_id: int
    chat: dict[str, Any]


@dataclass(slots=True, frozen=True)
class ChatPositionUpdated(DomainEvent):
    """Emitted when a chat's position in a chat list/folder changes."""

    chat_id: int
    order: int
    list_type: str


@dataclass(slots=True, frozen=True)
class NewMessageReceived(DomainEvent):
    """Emitted when a new message arrives in a chat."""

    chat_id: int
    message: dict[str, Any]


@dataclass(slots=True, frozen=True)
class MessageEdited(DomainEvent):
    """Emitted when a message's content is edited."""

    chat_id: int
    message_id: int
    content: dict[str, Any]


@dataclass(slots=True, frozen=True)
class MessageSendSucceeded(DomainEvent):
    """Emitted when TDLib replaces a just-sent message's temporary id with the real one."""

    chat_id: int
    old_message_id: int
    message: dict[str, Any]


@dataclass(slots=True, frozen=True)
class MessageSendFailed(DomainEvent):
    """Emitted when an outgoing message could not be sent."""

    chat_id: int
    message: dict[str, Any]
    error: str
    old_message_id: int = 0


@dataclass(slots=True, frozen=True)
class MessagesDeleted(DomainEvent):
    """Emitted when messages are deleted from a chat."""

    chat_id: int
    message_ids: tuple[int, ...]


@dataclass(slots=True, frozen=True)
class SecretChatUpdated(DomainEvent):
    """Emitted when a secret chat's state or key state changes."""

    secret_chat_id: int
    secret_chat: dict[str, Any]


@dataclass(slots=True, frozen=True)
class CallStateChanged(DomainEvent):
    """Emitted when a 1-on-1 voice call state changes."""

    call_id: int
    user_id: int
    state: str
    is_video: bool
    is_outgoing: bool
    emojis: tuple[str, ...] = ()
    reason: str = ""


@dataclass(slots=True, frozen=True)
class GroupCallUpdated(DomainEvent):
    """Emitted when a group voice/video call updates."""

    group_call_id: int
    data: dict[str, Any]


@dataclass(slots=True, frozen=True)
class GroupCallParticipantsUpdated(DomainEvent):
    """Emitted when a group voice chat's participants list updates."""

    group_call_id: int


@dataclass(slots=True, frozen=True)
class SpeechAnnounceRequested(DomainEvent):
    """Emitted when an accessible speech announcement should be spoken."""

    text: str
    interrupt: bool = False


@dataclass(slots=True, frozen=True)
class PlaybackStateChanged(DomainEvent):
    """Emitted when voice/audio/video playback starts, pauses, or stops."""

    message_id: int
    state: str  # "playing" | "paused" | "stopped"
    natural_end: bool = False
    title: str = ""
    artist: str = ""
    duration_sec: float = 0.0
    position_sec: float = 0.0
    volume: float = 1.0
    speed: float = 1.0


@dataclass(slots=True, frozen=True)
class ChatOnlineCountChanged(DomainEvent):
    """Emitted when a group's online member count updates."""

    chat_id: int
    online_count: int


@dataclass(slots=True, frozen=True)
class ChatActionUpdated(DomainEvent):
    """Emitted when someone is typing, recording voice, etc. in a chat."""

    chat_id: int
    user_id: int
    action_text: str


@dataclass(slots=True, frozen=True)
class MessageInteractionUpdated(DomainEvent):
    """Emitted when message reactions or view counts update."""

    chat_id: int
    message_id: int
    interaction_info: dict[str, Any]


@dataclass(slots=True, frozen=True)
class FileDownloadProgress(DomainEvent):
    """Emitted when TDLib updates a file's download progress or completion."""

    file_id: int
    local_path: str
    downloaded_size: int
    expected_size: int
    is_downloading_active: bool
    is_downloading_completed: bool


@dataclass(slots=True, frozen=True)
class ChatDraftUpdated(DomainEvent):
    """Emitted when a chat's cloud draft message syncs from another device."""

    chat_id: int
    draft_text: str


@dataclass(slots=True, frozen=True)
class ChatFoldersUpdated(DomainEvent):
    """Emitted when the user's Telegram chat folders list updates."""

    folders: tuple[dict[str, Any], ...]


@dataclass(slots=True, frozen=True)
class ChatUnreadMarked(DomainEvent):
    """Emitted when a chat's manual unread mark changes."""

    chat_id: int
    is_marked_as_unread: bool


@dataclass(slots=True, frozen=True)
class OpenUrlRequested(DomainEvent):
    """Emitted when a Telegram URL (t.me / tg://) should be handled inside the app."""

    url: str
