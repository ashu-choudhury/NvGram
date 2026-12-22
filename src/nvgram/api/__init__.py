"""The NVGram plugin API.

One import surface for plugins::

    from nvgram.api import Plugin, NewMessageReceived, hook, shortcut

``API_VERSION`` changes only when this contract breaks. Everything re-exported
here is kept stable across releases. The rest of NVGram may change between
releases, so a plugin that reaches deeper should expect to keep up with it; that
is information about the pace of development, not a restriction. Plugins are
ordinary in-process Python and may import, patch and replace anything.
"""

from __future__ import annotations

from nvgram.api.context import PluginContext, PluginSettings
from nvgram.api.errors import (
    PluginAPIError,
    PluginError,
    PluginManifestError,
    PluginShortcutError,
    PluginVersionError,
)
from nvgram.api.events import (
    EVENT_TYPES,
    AuthErrorEvent,
    AuthStage,
    AuthStateChanged,
    CallStateChanged,
    ChatActionUpdated,
    ChatDraftUpdated,
    ChatFoldersUpdated,
    ChatOnlineCountChanged,
    ChatPositionUpdated,
    ChatUnreadMarked,
    ChatUpdated,
    ConnectionStateChanged,
    DomainEvent,
    FileDownloadProgress,
    GroupCallParticipantsUpdated,
    GroupCallUpdated,
    MessageEdited,
    MessageInteractionUpdated,
    MessageSendFailed,
    MessageSendSucceeded,
    MessagesDeleted,
    NewMessageReceived,
    OpenUrlRequested,
    PlaybackStateChanged,
    SecretChatUpdated,
    SpeechAnnounceRequested,
    TDLibUpdateEvent,
    UserStatusChanged,
    UserUpdated,
)
from nvgram.api.hooks import HookSpec, collect_hooks, hook
from nvgram.api.manifest import PLUGIN_ID_RE, PluginManifest
from nvgram.api.permissions import (
    PERMISSION_DESCRIPTIONS,
    Permission,
    describe_permissions,
    parse_permissions,
)
from nvgram.api.plugin import Plugin
from nvgram.api.shortcuts import (
    ShortcutBinding,
    ShortcutIssue,
    ShortcutSpec,
    ShortcutTable,
    build_shortcut_table,
    collect_shortcuts,
    normalize_gesture,
    shortcut,
)
from nvgram.api.version import API_NAME, API_VERSION, describe_api
from nvgram.api.versions import compare_versions, parse_version, satisfies_minimum

__all__ = [
    "API_NAME",
    "API_VERSION",
    "AuthErrorEvent",
    "AuthStage",
    "AuthStateChanged",
    "CallStateChanged",
    "ChatActionUpdated",
    "ChatDraftUpdated",
    "ChatFoldersUpdated",
    "ChatOnlineCountChanged",
    "ChatPositionUpdated",
    "ChatUnreadMarked",
    "ChatUpdated",
    "ConnectionStateChanged",
    "DomainEvent",
    "EVENT_TYPES",
    "FileDownloadProgress",
    "GroupCallParticipantsUpdated",
    "GroupCallUpdated",
    "HookSpec",
    "MessageEdited",
    "MessageInteractionUpdated",
    "MessageSendFailed",
    "MessageSendSucceeded",
    "MessagesDeleted",
    "NewMessageReceived",
    "OpenUrlRequested",
    "PERMISSION_DESCRIPTIONS",
    "PLUGIN_ID_RE",
    "Permission",
    "PlaybackStateChanged",
    "Plugin",
    "PluginAPIError",
    "PluginContext",
    "PluginError",
    "PluginManifest",
    "PluginManifestError",
    "PluginSettings",
    "PluginShortcutError",
    "PluginVersionError",
    "SecretChatUpdated",
    "ShortcutBinding",
    "ShortcutIssue",
    "ShortcutSpec",
    "ShortcutTable",
    "SpeechAnnounceRequested",
    "TDLibUpdateEvent",
    "UserStatusChanged",
    "UserUpdated",
    "build_shortcut_table",
    "collect_hooks",
    "collect_shortcuts",
    "compare_versions",
    "describe_api",
    "describe_permissions",
    "hook",
    "normalize_gesture",
    "parse_permissions",
    "parse_version",
    "satisfies_minimum",
    "shortcut",
]
