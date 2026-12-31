"""Accessible Conversation View with native GTK3 virtual DataViewCtrl, Space playback, and Context Menu."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit
from typing import Any

import wx
import wx.adv
import wx.dataview as dv

from nvgram.a11y.gtk_list import (
    apply_gtk_list_a11y,
    disable_gtk_list_typeahead,
    move_list_cursor,
)
from nvgram.ui.message_window import needs_newest_fetch, newest_loaded_id
from nvgram.ui.prefetch_window import needs_more
from nvgram.ui.scroll_anchor import anchor_entry, anchor_row, is_stale
from nvgram.ui.action_panel_plan import (
    FOCUS_FALLBACK,
    FOCUS_RESTORE,
    FOCUS_RESTORE_SLOT,
    ActionPanelPlan,
    control_class,
    plan_action_panel,
)
from nvgram.services.integrated import draft_text as read_draft
from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    ChatActionUpdated,
    ChatDraftUpdated,
    ChatOnlineCountChanged,
    ChatUpdated,
    FileDownloadProgress,
    MessageEdited,
    MessageInteractionUpdated,
    MessageSendFailed,
    MessageSendSucceeded,
    MessagesDeleted,
    NewMessageReceived,
    OpenUrlRequested,
    PlaybackStateChanged,
    RateLimited,
    SpeechAnnounceRequested,
    UserStatusChanged,
)
from nvgram.media.audio_service import AudioService
from nvgram.media.call_service import CallService
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService, format_user_status
from nvgram.services.link_service import is_telegram_url
from nvgram.services.message_service import (
    MessageService,
    SAFE_MESSAGE_UTF16_UNITS,
    _utf16_len as _msg_utf16_len,
    format_message_read_date,
    normalize_message_newlines,
    split_telegram_message,
)
from nvgram.services.secret_chat_service import SecretChatService
from nvgram.ui.bot_keyboard_dialog import BotKeyboardDialog
from nvgram.ui.file_dialogs import copy_saved_file, prompt_open_files, prompt_save_file
from nvgram.ui.forward_dialog import ForwardDialog, ForwardTarget
from nvgram.ui.gif_dialog import GifDialog
from nvgram.ui.group_manage_dialog import GroupManageDialog, PinnedMessagesDialog
from nvgram.ui.menu_utils import extract_invite_link, popup_menu_at
from nvgram.ui.message_formatting import (
    format_call_summary,
    format_duration,
    format_message_body,
    format_message_preview,
)
from nvgram.ui.poll_dialog import CreatePollDialog, ViewPollDialog
from nvgram.ui.profile_dialog import ProfileDialog
from nvgram.ui.schedule_dialog import ScheduledQueueDialog, ScheduleSendDialog
from nvgram.ui.sticker_dialog import StickerDialog
from nvgram.ui.topics_panel import TopicsDialog
from nvgram.core.user_message import plain

logger = logging.getLogger(__name__)


_DANGEROUS_FILE_EXTS = frozenset(
    {
        ".appimage",
        ".bat",
        ".cmd",
        ".com",
        ".desktop",
        ".exe",
        ".jar",
        ".js",
        ".jse",
        ".msi",
        ".ps1",
        ".py",
        ".scr",
        ".sh",
        ".vbs",
        ".wsf",
    }
)


def _safe_launch_local_file(parent: wx.Window, path: str) -> bool:
    """Confirm before opening downloaded executable or script files."""
    p = Path(path)
    if not p.is_file():
        return False
    if p.suffix.lower() in _DANGEROUS_FILE_EXTS:
        res = wx.MessageBox(
            f"The file '{p.name}' can run code on your computer.\nOpen it anyway?",
            "Security Warning",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            parent,
        )
        if res != wx.YES:
            return False
    return bool(wx.LaunchDefaultApplication(str(p)))


def _utf16_slice(text: str, offset: int, length: int) -> str:
    """Slice a string using TDLib's UTF-16 code-unit offset and length."""
    if offset < 0 or length <= 0:
        return ""
    raw = text.encode("utf-16-le")
    start = offset * 2
    end = (offset + length) * 2
    return raw[start:end].decode("utf-16-le", errors="ignore")


def _utf16_len(text: str) -> int:
    """Return length of *text* in UTF-16 code units (used by TDLib entities)."""
    return len(text.encode("utf-16-le")) // 2


_MENTION_BOUNDARY_CHARS = frozenset(" \t\r\n([{\"'")


def extract_mention_token(text: str, cursor_pos: int) -> tuple[int, int, str] | None:
    """Return (at_index, cursor_pos, query) if caret is inside an @mention token."""
    pos = max(0, min(cursor_pos, len(text)))
    before = text[:pos]
    at_idx = before.rfind("@")
    if at_idx < 0:
        return None
    if at_idx > 0 and before[at_idx - 1] not in _MENTION_BOUNDARY_CHARS:
        return None
    query = before[at_idx + 1 :]
    if any(ch.isspace() for ch in query):
        return None
    return (at_idx, pos, query)


def extract_command_token(text: str, cursor_pos: int) -> tuple[int, int, str] | None:
    """Return (0, cursor_pos, query) if caret is inside a leading /command token."""
    pos = max(0, min(cursor_pos, len(text)))
    before = text[:pos]
    if not before.startswith("/"):
        return None
    query = before[1:]
    if any(ch.isspace() for ch in query):
        return None
    return (0, pos, query)


def adjust_mention_spans(
    old_text: str, new_text: str, mentions: list[tuple[Any, ...]]
) -> list[tuple[Any, ...]]:
    """Shift tracked mention spans after an edit, dropping any span whose text changed."""
    if not mentions or old_text == new_text:
        return list(mentions)
    # Find common prefix and suffix to locate the edited range cleanly.
    prefix = 0
    min_len = min(len(old_text), len(new_text))
    while prefix < min_len and old_text[prefix] == new_text[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < min_len - prefix
        and old_text[len(old_text) - 1 - suffix] == new_text[len(new_text) - 1 - suffix]
    ):
        suffix += 1
    old_edit_end = len(old_text) - suffix
    delta = len(new_text) - len(old_text)

    updated: list[tuple[Any, ...]] = []
    for item in mentions:
        if len(item) < 4:
            updated.append(item)
            continue
        uid, name, start, end = item[0], str(item[1]), int(item[2]), int(item[3])
        if end <= prefix:
            new_start, new_end = start, end
        elif start >= old_edit_end:
            new_start, new_end = start + delta, end + delta
        else:
            # Edit overlapped the tracked mention span; invalidate it.
            continue
        if (
            0 <= new_start < new_end <= len(new_text)
            and new_text[new_start:new_end] == name
            and not (
                new_end < len(new_text)
                and (new_text[new_end].isalnum() or new_text[new_end] == "_")
            )
        ):
            updated.append((uid, name, new_start, new_end))
    return updated


def partition_mentions_for_chunk(
    chunk: str, chunk_offset: int, remaining_mentions: list[tuple[Any, ...]]
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """Return ``(chunk_mentions_rebased, still_remaining)`` using exact Python indices."""
    chunk_end = chunk_offset + len(chunk)
    mine: list[tuple[Any, ...]] = []
    leftover: list[tuple[Any, ...]] = []
    for item in remaining_mentions:
        if len(item) >= 4:
            uid, name, start, end = item[0], item[1], int(item[2]), int(item[3])
            if chunk_offset <= start and end <= chunk_end:
                mine.append((uid, name, start - chunk_offset, end - chunk_offset))
            else:
                leftover.append(item)
        else:
            leftover.append(item)
    return mine, leftover


def build_mention_entities(
    text: str, tracked_mentions: list[tuple[Any, ...]]
) -> list[dict[str, Any]]:
    """Create TDLib textEntityTypeMentionName entities for tracked spans in *text*.

    Supports both exact span tuples ``(uid, display_name, start, end)`` and
    legacy ``(uid, display_name)`` tuples. Rejects mentions whose span was edited
    into a different word (e.g. ``Ann`` edited to ``Annual``).
    """
    if not text or not tracked_mentions:
        return []
    entities: list[dict[str, Any]] = []
    search_from = 0
    for item in tracked_mentions:
        if len(item) >= 4:
            uid, display_name, start, end = item[0], item[1], int(item[2]), int(item[3])
            name = str(display_name)
            if not uid or not name or start < 0 or end > len(text) or text[start:end] != name:
                continue
            if end < len(text) and (text[end].isalnum() or text[end] == "_"):
                continue
            idx = start
        else:
            uid, display_name = item[0], item[1]
            name = str(display_name).strip()
            if not uid or not name:
                continue
            idx = text.find(name, search_from)
            if idx < 0:
                continue
            end = idx + len(name)
            if end < len(text) and (text[end].isalnum() or text[end] == "_"):
                continue
            search_from = end
        offset = _utf16_len(text[:idx])
        length = _utf16_len(name)
        entities.append(
            {
                "@type": "textEntity",
                "offset": offset,
                "length": length,
                "type": {"@type": "textEntityTypeMentionName", "user_id": int(uid)},
            }
        )
    return entities


def merge_text_entities(
    base: list[dict[str, Any]] | None, extra: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """Merge non-overlapping TDLib textEntity lists sorted by UTF-16 offset."""
    if not extra:
        return base
    merged = list(base or ())
    occupied = [
        (int(e.get("offset", 0)), int(e.get("offset", 0)) + int(e.get("length", 0)))
        for e in merged
    ]
    for ent in extra:
        start = int(ent.get("offset", 0))
        end = start + int(ent.get("length", 0))
        if end <= start:
            continue
        if any(not (end <= s or start >= o_end) for s, o_end in occupied):
            continue
        merged.append(ent)
        occupied.append((start, end))
    merged.sort(key=lambda e: (int(e.get("offset", 0)), int(e.get("length", 0))))
    return merged or None


_CLIPBOARD_IMAGE_FORMATS: tuple[tuple[str, str], ...] = (
    ("image/png", ".png"),
    ("image/jpeg", ".jpg"),
    ("image/webp", ".webp"),
    ("image/gif", ".gif"),
    ("image/bmp", ".bmp"),
)


def parse_clipboard_uri_list(raw: str | bytes) -> list[str]:
    """Parse text/uri-list or x-special/gnome-copied-files into existing file paths."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="ignore")
    else:
        text = raw
    text = text.replace("\x00", "").lstrip("\ufeff")
    paths: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower() in ("copy", "cut"):
            continue
        if s.startswith("file://"):
            parsed = urlsplit(s)
            if parsed.hostname not in (None, "", "localhost"):
                continue
            candidate = unquote(parsed.path)
        else:
            candidate = s
        if not candidate or candidate in seen:
            continue
        if Path(candidate).is_file():
            seen.add(candidate)
            paths.append(candidate)
    return paths


def extract_clipboard_raw_paths(raw: str | bytes) -> list[str]:
    """Parse text/uri-list or x-special/gnome-copied-files without requiring file existence."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="ignore")
    else:
        text = raw
    text = text.replace("\x00", "").lstrip("\ufeff")
    paths: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.lower() in ("copy", "cut"):
            continue
        if s.startswith("file://"):
            parsed = urlsplit(s)
            if parsed.hostname not in (None, "", "localhost"):
                continue
            candidate = unquote(parsed.path)
        elif s.startswith("/"):
            candidate = s
        else:
            continue
        if candidate and candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)
    return paths


def parse_clipboard_plain_text_files(text: str) -> list[str]:
    """If plain text consists solely of existing local file paths or file:// URIs, return them."""
    cleaned = text.replace("\x00", "").lstrip("\ufeff").strip()
    if not cleaned:
        return []
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return []
    paths: list[str] = []
    seen: set[str] = set()
    for line in lines:
        if line.startswith("file://"):
            parsed = urlsplit(line)
            if parsed.hostname not in (None, "", "localhost"):
                return []
            candidate = unquote(parsed.path)
        elif line.startswith("/"):
            candidate = line
        else:
            return []
        if not candidate or not Path(candidate).is_file():
            return []
        if candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)
    return paths


def is_clipboard_svg_markup(text: str) -> bool:
    """Return True when plain text looks like a standalone SVG document."""
    stripped = text.replace("\x00", "").strip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if not lowered.endswith("</svg>"):
        return False
    return lowered.startswith("<svg") or (lowered.startswith("<?xml") and "<svg" in lowered)


def extract_message_interactive_items(
    msg: dict[str, Any] | None,
    *,
    reply_info: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract clickable links, /commands, @mentions, #tags, reply jump, and inline buttons."""
    if not msg or msg.get("@type") == "unread_separator":
        return []
    items: list[dict[str, Any]] = []
    reply_to = msg.get("reply_to")
    if isinstance(reply_to, dict):
        target_id = int(reply_to.get("message_id", 0))
        reply_chat_id = int(reply_to.get("chat_id", 0))
        if target_id > 0:
            if reply_info and reply_info.get("sender") and reply_info.get("snippet"):
                label = f"Reply to {reply_info['sender']}: {reply_info['snippet']}"
            elif reply_info and reply_info.get("sender"):
                label = f"Reply to {reply_info['sender']}"
            else:
                label = "Jump to Replied Message"
            items.append(
                {
                    "kind": "jump_reply",
                    "label": label,
                    "value": str(target_id),
                    "message_id": target_id,
                    "chat_id": reply_chat_id,
                }
            )
    seen_values: set[str] = set()
    content = msg.get("content", {})
    ft = content.get("text") or content.get("caption")
    if isinstance(ft, dict):
        text = str(ft.get("text", ""))
        covered = []
        for ent in ft.get("entities", ()):
            etype = ent.get("type", {})
            tname = etype.get("@type", "")
            sub = _utf16_slice(text, int(ent.get("offset", 0)), int(ent.get("length", 0)))
            if not sub:
                continue
            if tname in ("textEntityTypeUrl", "textEntityTypeTextUrl"):
                start = int(ent.get("offset", 0))
                covered.append((start, start + int(ent.get("length", 0))))
            if tname == "textEntityTypeUrl":
                url = sub if "://" in sub else f"https://{sub}"
                items.append({"kind": "url", "label": f"Link: {sub}", "value": url})
                seen_values.add(url)
            elif tname == "textEntityTypeTextUrl":
                url = str(etype.get("url", ""))
                if url:
                    items.append({"kind": "url", "label": f"Link: {sub}", "value": url})
                    seen_values.add(url)
            elif tname == "textEntityTypeEmailAddress":
                val = f"mailto:{sub}"
                items.append({"kind": "url", "label": f"Email: {sub}", "value": val})
                seen_values.add(val)
            elif tname == "textEntityTypeBotCommand":
                val = f"{sub} "
                items.append({"kind": "populate", "label": f"Command: {sub}", "value": val})
                seen_values.add(val)
            elif tname == "textEntityTypeMention":
                val = sub.lstrip("@")
                items.append({"kind": "open_mention", "label": f"Open {sub}", "value": val})
                seen_values.add(f"mention:{val}")
            elif tname == "textEntityTypeHashtag":
                items.append({"kind": "search_tag", "label": f"Search {sub}", "value": sub})
                seen_values.add(f"tag:{sub}")

        # Fallback regex scan in case TDLib omitted entities for plain URLs, /commands, or @mentions
        for m in re.finditer(
            r"(tg://[^\s<>()]+|https?://[^\s<>()]+|www\.[^\s<>()]+|(?:t\.me|telegram\.(?:me|dog))/[^\s<>()]+)",
            text,
        ):
            offset = len(text[:m.start()].encode("utf-16-le")) // 2
            if any(a <= offset < b for a, b in covered):
                continue
            raw_url = m.group(1).rstrip(".,;:!?)]}")
            url = raw_url if "://" in raw_url else f"https://{raw_url}"
            if url not in seen_values:
                items.append({"kind": "url", "label": f"Link: {raw_url}", "value": url})
                seen_values.add(url)
        for m in re.finditer(r"(?:^|\s)(/[a-zA-Z0-9_]{1,32}(?:@[a-zA-Z0-9_]+)?)", text):
            cmd = m.group(1)
            val = f"{cmd} "
            if val not in seen_values:
                items.append({"kind": "populate", "label": f"Command: {cmd}", "value": val})
                seen_values.add(val)
        for m in re.finditer(r"(?:^|\s)(@[a-zA-Z0-9_]{3,32})", text):
            mention = m.group(1)
            val = mention.lstrip("@")
            key = f"mention:{val}"
            if key not in seen_values:
                items.append({"kind": "open_mention", "label": f"Open {mention}", "value": val})
                seen_values.add(key)

    preview = content.get("link_preview") or {}
    address = preview.get("url")
    if address and address not in seen_values and not any(i["kind"] == "url" for i in items):
        items.append({"kind":"url", "label":"Link preview", "value":address})
    rm = msg.get("reply_markup") or {}
    if rm.get("@type") == "replyMarkupInlineKeyboard":
        mid = int(msg.get("id", 0))
        for row in rm.get("rows", ()):
            for btn in row:
                btext = str(btn.get("text", "Button"))
                btype = btn.get("type", {})
                btname = btype.get("@type", "")
                if btname == "inlineKeyboardButtonTypeUrl":
                    url = str(btype.get("url", ""))
                    items.append({"kind": "url", "label": f"Button: {btext}", "value": url})
                elif btname == "inlineKeyboardButtonTypeCallback":
                    items.append(
                        {
                            "kind": "callback",
                            "label": f"Button: {btext}",
                            "value": str(btype.get("data", "")),
                            "message_id": mid,
                        }
                    )
                elif btname == "inlineKeyboardButtonTypeSwitchInline":
                    items.append(
                        {
                            "kind": "populate",
                            "label": f"Button: {btext}",
                            "value": str(btype.get("query", "")),
                        }
                    )
                elif btname == "inlineKeyboardButtonTypeCopyText":
                    items.append(
                        {
                            "kind": "copy",
                            "label": f"Button: {btext}",
                            "value": str(btype.get("text", "")),
                        }
                    )
                else:
                    items.append({"kind": "unsupported", "label": f"Button: {btext}", "value": btname})
    for item in items:
        if item["kind"] != "url":
            continue
        target = item["value"]
        title = preview.get("title") or preview.get("site_name") if target == address else None
        label = title or item["label"]
        item["label"] = label if target in label else f"{label} — {target}"
    return items


def open_focus_target(
    *, composer_shown: bool, composer_enabled: bool, join_prompt_shown: bool
) -> str:
    """Where keyboard focus belongs when a chat opens: "composer" or "messages".

    A read-only channel keeps its composer on screen but disabled, and a disabled
    control cannot take keyboard focus, so asking only whether the composer was
    shown left focus nowhere at all. Whatever the reason he cannot type there,
    focus has to land somewhere he can read.
    """
    if join_prompt_shown or not composer_shown or not composer_enabled:
        return "messages"
    return "composer"


class _MessageListModel(dv.DataViewVirtualListModel):
    """Virtual model for native GtkTreeView / DataViewCtrl message list."""

    def __init__(self, formatter: Callable[[dict[str, Any]], str]) -> None:
        super().__init__(0)
        self._formatter = formatter
        self.messages: list[dict[str, Any]] = []
        self._text_cache: dict[int, str] = {}
        self.playing_message_id: int | None = None
        self.file_progress: dict[int, FileDownloadProgress] = {}

    def GetColumnCount(self) -> int:  # noqa: N802
        return 1

    def GetColumnType(self, col: int) -> str:  # noqa: N802
        return "string"

    def GetValueByRow(self, row: int, col: int) -> str:  # noqa: N802
        if not (0 <= row < len(self.messages)):
            return ""
        msg = self.messages[row]
        mid = int(msg.get("id", row))
        cached = self._text_cache.get(mid)
        if cached is None:
            cached = self._formatter(msg)
            self._text_cache[mid] = cached
        if self.playing_message_id == mid:
            return f"Playing: {cached}"
        return cached

    def set_messages(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages
        self._text_cache.clear()
        self.Reset(len(messages))

    def prepend_messages(self, older: list[dict[str, Any]]) -> None:
        self.messages = older + self.messages
        self._text_cache.clear()
        self.Reset(len(self.messages))

    def append_message(self, msg: dict[str, Any]) -> bool:
        """Append a message unless that id is already in the list.

        A live update and a page fetch can both carry the same message, and one
        row per id is the rule. It lives here so no caller can forget it, the
        way the paging paths already filtered. Returns whether a row was added.
        """
        mid = int(msg.get("id", 0) or 0)
        if mid > 0:
            for existing in self.messages:
                if int(existing.get("id", 0) or 0) == mid:
                    return False
        self.messages.append(msg)
        self.RowAppended()
        return True

    def refresh_message_id(self, message_id: int) -> None:
        self._text_cache.pop(message_id, None)
        for idx, m in enumerate(self.messages):
            if int(m.get("id", -1)) == message_id:
                self.RowChanged(idx)
                break


# One page of history. 100 is TDLib's documented maximum for getChatHistory,
# not a tuning constant: "limit ... must be positive and can't be greater than
# 100" (td_api.tl v1.8.71).
_PAGE_SIZE = 100

# getChatHistory only accepts offsets from -99 to -1 for newer messages, so the
# newer fetch anchors one short of a full page: the anchor plus 99 newer
# messages still fills a 100-row page.
_NEWER_OFFSET = -99

# One Page Up / Page Down press moves this many messages.
_PAGE_STEP = 100

# Edge checks are throttled, so a fast scroll does not become a request storm.
_EDGE_CHECK_THROTTLE_S = 0.15

# How many pages Home may walk back in one press before it stops and says so.
_HOME_MAX_PAGES = 40


class _VirtualMessageList(dv.DataViewCtrl):
    """Native virtual message list (GtkTreeView on Linux) with lazy pagination."""

    def __init__(
        self,
        parent: wx.Window,
        formatter: Callable[[dict[str, Any]], str],
        on_reach_top: Callable[[], None],
        on_message_viewed: Callable[[int], None] | None = None,
        on_message_selected: Callable[[dict[str, Any] | None], None] | None = None,
        on_reach_bottom: Callable[[], None] | None = None,
        on_scroll_activity: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, style=dv.DV_SINGLE | dv.DV_NO_HEADER)
        self.SetName("Messages")
        self._model = _MessageListModel(formatter)
        self.AssociateModel(self._model)
        self._col = self.AppendTextColumn("", 0, width=780)
        self._on_reach_top = on_reach_top
        self._on_reach_bottom = on_reach_bottom
        self._on_scroll_activity = on_scroll_activity
        self._on_message_viewed = on_message_viewed
        self._on_message_selected = on_message_selected
        self._suppress_select_event = False
        apply_gtk_list_a11y(self, "Messages")
        disable_gtk_list_typeahead(self)
        wx.CallAfter(self._ensure_list_a11y)

        self.Bind(wx.EVT_SIZE, self._on_resize)
        self.Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_selection_changed)
        self.Bind(wx.EVT_SHOW, self._on_show_a11y)
        self.Bind(wx.EVT_MOUSEWHEEL, self._on_scroll_activity_event)

    def _ensure_list_a11y(self) -> None:
        if self:
            apply_gtk_list_a11y(self, "Messages")
            disable_gtk_list_typeahead(self)

    def _on_show_a11y(self, event: wx.ShowEvent) -> None:
        if event.IsShown():
            self._ensure_list_a11y()
        event.Skip()

    def _on_scroll_activity_event(self, event: wx.Event) -> None:
        if self._on_scroll_activity is not None:
            self._on_scroll_activity()
        event.Skip()

    def cursor_metrics(self) -> tuple[int, int, int, int] | None:
        """(count, cursor row, row height, cursor top) in pixels, or None."""
        count = len(self._model.messages)
        idx = self.get_selected_index()
        if count <= 0 or idx < 0:
            return None
        item = self._model.GetItem(idx)
        if not item.IsOk():
            return None
        rect = self.GetItemRect(item)
        row_height = rect.height or 24
        return count, idx, row_height, rect.y

    def _on_resize(self, event: wx.SizeEvent) -> None:
        w = max(200, self.GetClientSize().width - 24)
        self._col.SetWidth(w)
        event.Skip()

    def get_selected_index(self) -> int:
        item = self.GetSelection()
        return self._model.GetRow(item) if item.IsOk() else -1

    def get_selected_raw_message(self) -> dict[str, Any] | None:
        idx = self.get_selected_index()
        if 0 <= idx < len(self._model.messages):
            return self._model.messages[idx]
        return None

    def get_selected_message(self) -> dict[str, Any] | None:
        msg = self.get_selected_raw_message()
        if msg is not None and msg.get("@type") == "unread_separator":
            return None
        return msg

    def select_row(self, row: int) -> None:
        if 0 <= row < len(self._model.messages):
            self._suppress_select_event = True
            try:
                item = self._model.GetItem(row)
                # GTK moves the single selection with the cursor. Clearing it first
                # generates a separate "not selected" accessibility event.
                if self.GetCurrentItem() != item:
                    self.SetCurrentItem(item)
                if self.get_selected_index() != row:
                    self.Select(item)
                self.EnsureVisible(item)
                # wx moves its own current row and the GTK selection, but not
                # GtkTreeView's cursor, and the cursor is what a screen reader
                # follows: a jump announced the row while the cursor stayed
                # behind, so the next arrow key carried on from the old place.
                if self.IsShownOnScreen() and self._model.messages:
                    move_list_cursor(self, row)
            finally:
                self._suppress_select_event = False

    def _on_selection_changed(self, event: dv.DataViewEvent) -> None:
        if self._suppress_select_event:
            event.Skip()
            return
        self._notify_selection()
        event.Skip()

    def _notify_selection(self) -> None:
        idx = self.get_selected_index()
        if idx < 0:
            # No row is selected, which happens between a reset and the new
            # selection. Never present that as "nothing selected".
            return
        if self._on_scroll_activity is not None and self._model.messages and idx >= 0:
            # Distance in pixels, not rows: a short list cannot scroll at all
            # and a row-count rule never asks for more there.
            self._on_scroll_activity()
        if 0 <= idx < len(self._model.messages) and self._on_message_viewed is not None:
            mid = int(self._model.messages[idx].get("id", 0))
            if mid > 0:
                self._on_message_viewed(mid)
        if self._on_message_selected is not None:
            self._on_message_selected(self.get_selected_raw_message())

    def set_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        select_last: bool = True,
        select_index: int | None = None,
    ) -> None:
        # The model reset drops the old selection before the new one exists.
        # Letting that through presents an unselected list, which a screen
        # reader announces as "nothing selected" in the middle of a jump.
        self._suppress_select_event = True
        try:
            self._model.set_messages(messages)
            self._ensure_list_a11y()
            if not messages:
                if self._on_message_selected is not None:
                    self._on_message_selected(None)
                return
            if select_index is not None and 0 <= select_index < len(messages):
                self.select_row(select_index)
            elif select_last:
                self.select_row(len(messages) - 1)
        finally:
            self._suppress_select_event = False
        if self._on_message_selected is not None:
            self._on_message_selected(self.get_selected_raw_message())

    def prepend_messages(self, older: list[dict[str, Any]]) -> None:
        if not older:
            return
        prev_idx = max(0, self.get_selected_index())
        self._model.prepend_messages(older)
        self.select_row(prev_idx + len(older))

    def append_message(self, msg: dict[str, Any]) -> bool:
        return self._model.append_message(msg)

    def append_messages(self, newer: list[dict[str, Any]]) -> None:
        if not newer:
            return
        for msg in newer:
            self._model.append_message(msg)

    def ensure_visible_row(self, row: int) -> None:
        """Scroll to a row only when there is a realised tree to scroll.

        Asking a DataViewCtrl to scroll before its tree exists trips GTK's
        gtk_tree_view_scroll_to_cell assertion, which is noise in the terminal
        and nothing the user can act on.
        """
        if not (0 <= row < len(self._model.messages)):
            return
        if not self.IsShownOnScreen() or self._model.GetCount() <= 0:
            return
        item = self._model.GetItem(row)
        if item.IsOk():
            self.EnsureVisible(item)

    def oldest_message_id(self) -> int:
        return int(self._model.messages[0]["id"]) if self._model.messages else 0


class ConversationPanel(wx.Panel):
    """Chat conversation panel: Header -> Virtual Messages List -> Composer."""

    def __init__(
        self,
        parent: wx.Window,
        bus: EventBus,
        client: ClientService,
        chat_svc: ChatService,
        msg_svc: MessageService,
        secret_svc: SecretChatService,
        call_svc: CallService,
        audio_svc: AudioService,
        run_async: Callable[[Any], None],
        on_back: Callable[[], None],
        on_open_chat: Callable[[int], None] | None = None,
        preferences: Any = None,
        on_start_call: Callable[[int, bool, dict[str, Any]], None] | None = None,
        save_preferences: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._bus = bus
        self._client = client
        self._chat_svc = chat_svc
        self._msg_svc = msg_svc
        self._secret_svc = secret_svc
        self._on_start_call = on_start_call
        self._audio_svc = audio_svc
        self._run_async = run_async
        self._on_back = on_back
        self._on_open_chat = on_open_chat
        self._preferences = preferences
        self._save_preferences = save_preferences
        self.download_names: dict[int, str] = {}
        # Controls currently on the message action bar, in draw order, and the
        # items they stand for. Kept in step by _apply_action_plan so a control
        # can be relabelled instead of destroyed when its state changes.
        self._action_items: list[dict[str, Any]] = []
        self._action_ctrls: list[wx.Window] = []
        self._reply_kb_items: list[dict[str, Any]] = []
        self._reply_kb_ctrls: list[wx.Window] = []
        self.jump_history: list[int] = []
        self._chat_id: int | None = None
        self._reply_to_id: int = 0
        self._reply_quote: str = ""
        self._loading_older = False
        self._older_exhausted = False
        self._loading_newer = False
        self._newer_exhausted = False
        # Where the user was trying to go when they hit the edge of the loaded
        # window, and whether they have already been told it is loading.
        self._pending_direction = 0
        self._edge_announced = False
        self._pending_jump = 0
        self._last_edge_check = 0.0
        self._pending_newer_count = 0
        self._active_action: str = ""
        self._last_typing_sent: float = 0.0
        self._draft_timer: wx.CallLater | None = None
        self._updating_draft_from_remote = False
        self._bot_commands: list[tuple[str, str]] = []
        self._suggestion_mode: str = ""  # "" | "cmd" | "mention"
        self._suggestion_items: list[dict[str, Any]] = []
        self._suggestion_span: tuple[int, int] = (0, 0)
        self._mention_timer: wx.CallLater | None = None
        self._mention_seq: int = 0
        self._pending_mentions: list[tuple[int, str]] = []
        self._recording_chat_id: int | None = None
        self._member_cache: dict[int, list[dict[str, Any]]] = {}
        self._last_suggestion_announce_key: tuple[str, int, str] | None = None
        self._inline_query_id: int = 0
        self._inline_results: list[dict[str, Any]] = []
        self._inline_timer: wx.CallLater | None = None
        self._inline_seq: int = 0
        self._bot_user_id: int = 0
        self._selected_ids: set[int] = set()
        self._message_thread_id: int = 0
        self._optimistic_counter: int = 0
        # Final messages that arrived (succeeded or failed) before the send's own
        # response did, keyed by the temporary id the row will carry.
        self._send_replacements: dict[int, dict[str, Any]] = {}
        # How many people read a message, once we have asked. The menu label
        # carries the number so he does not have to open it to find out.
        self._viewer_counts: dict[int, int] = {}
        self._reply_cache: dict[tuple[int, int], dict[str, Any] | None] = {}
        self._pending_reply_fetches: set[tuple[int, int]] = set()

        root = wx.BoxSizer(wx.VERTICAL)

        # 1. Exact Unigram ChatView.xaml Top Header Bar:
        #    [Back] [Chat/Group Info (Title + Subtitle)] [Call] [Search] [More Options]
        header = wx.BoxSizer(wx.HORIZONTAL)
        self._back_btn = wx.Button(self, label="Back")
        self._profile_btn = wx.Button(self, label="Profile")
        self._profile_btn.SetMinSize((110, -1))
        self._voice_call_btn = wx.Button(self, label="Call")
        self._search_btn = wx.Button(self, label="Search")
        self._more_btn = wx.Button(self, label="More Options")
        self._more_btn.SetName("More options")
        self._more_btn.SetToolTip("Manage, topics, pinned messages, mute, and chat options")

        header.Add(self._back_btn, 0, wx.RIGHT, 6)
        header.Add(self._profile_btn, 1, wx.RIGHT, 6)
        header.Add(self._voice_call_btn, 0, wx.RIGHT, 6)
        header.Add(self._search_btn, 0, wx.RIGHT, 6)
        header.Add(self._more_btn, 0)
        root.Add(header, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 1a. Pinned Messages & contextual bar (directly below the top header / More Options)
        self._pinned_bar = wx.Panel(self)
        self._pinned_bar.SetName("Pinned messages bar")
        pinned_row = wx.BoxSizer(wx.HORIZONTAL)
        self._pinned_btn = wx.Button(self._pinned_bar, label="Pinned Messages")
        self._pinned_btn.SetName("Open pinned messages list")
        self._pinned_btn.SetToolTip("View all pinned messages")
        self._join_btn = wx.Button(self._pinned_bar, label="Join")
        self._join_btn.Hide()
        self._start_bot_btn = wx.Button(self._pinned_bar, label="Start Bot")
        self._start_bot_btn.Hide()
        pinned_row.Add(self._pinned_btn, 0, wx.RIGHT, 6)
        pinned_row.Add(self._join_btn, 0, wx.RIGHT, 6)
        pinned_row.Add(self._start_bot_btn, 0)
        self._pinned_bar.SetSizer(pinned_row)
        root.Add(self._pinned_bar, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # Secondary action buttons kept off the top header (surfaced through More Options)
        self._e2ee_btn = wx.Button(self, label="🔒 E2EE Key")
        self._e2ee_btn.Hide()
        self._topics_btn = wx.Button(self, label="Topics")
        self._topics_btn.Hide()
        self._manage_btn = wx.Button(self, label="Manage")
        self._manage_btn.Hide()

        # 1b. Non-member Join Preview Panel (shown for unjoined groups instead of messages/composer)
        self._join_panel = wx.Panel(self)
        join_sizer = wx.BoxSizer(wx.VERTICAL)
        self._join_prompt = wx.StaticText(self._join_panel, label="")
        self._join_panel_btn = wx.Button(self._join_panel, label="Join Group")
        join_sizer.AddStretchSpacer(1)
        join_sizer.Add(self._join_prompt, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALL, 12)
        join_sizer.Add(self._join_panel_btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 12)
        join_sizer.AddStretchSpacer(1)
        self._join_panel.SetSizer(join_sizer)
        self._join_panel.Hide()
        root.Add(self._join_panel, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)

        # 2. Virtual Lazy Messages List
        self._msg_list = _VirtualMessageList(
            self,
            formatter=self._format_message,
            on_reach_top=self._on_reach_top,
            on_message_viewed=self._on_message_viewed,
            on_message_selected=self._on_message_selected,
            on_reach_bottom=self._on_reach_bottom,
            on_scroll_activity=self._check_edges,
        )
        root.Add(self._msg_list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)

        # 2a0. Bottom Chat Navigation Bar (Unigram-style jump badges below message list)
        self._jump_bar = wx.Panel(self)
        self._jump_bar.SetName("Chat navigation")
        jump_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._mentions_btn = wx.Button(self._jump_bar, label="@ Mentions")
        self._mentions_btn.SetName("Jump to unread mention")
        self._mentions_btn.Hide()
        self._reactions_btn = wx.Button(self._jump_bar, label="♥ Next Reaction")
        self._reactions_btn.SetName("Jump to next unread reaction")
        self._reactions_btn.SetToolTip("Jump to next unread reaction")
        self._reactions_btn.Hide()
        self._latest_btn = wx.Button(self._jump_bar, label="Latest")
        self._latest_btn.SetName("Go to most recent message")
        self._latest_btn.SetToolTip("Go to most recent message")
        jump_sizer.Add(self._mentions_btn, 0, wx.RIGHT, 6)
        jump_sizer.Add(self._reactions_btn, 0, wx.RIGHT, 6)
        jump_sizer.AddStretchSpacer(1)
        jump_sizer.Add(self._latest_btn, 0)
        self._jump_bar.SetSizer(jump_sizer)
        root.Add(self._jump_bar, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 2a. Selected Message Interactive Links & Buttons Bar (Unigram-style Tab target)
        self._msg_actions_panel = wx.Panel(self)
        self._msg_actions_panel.SetName("Message Links and Buttons")
        self._msg_actions_sizer = wx.WrapSizer(wx.HORIZONTAL)
        self._msg_actions_panel.SetSizer(self._msg_actions_sizer)
        self._msg_actions_panel.Hide()
        root.Add(self._msg_actions_panel, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 2b. Bot Reply Keyboard Bar (hidden unless bot sends replyMarkupShowKeyboard)
        self._reply_kb_panel = wx.Panel(self)
        self._reply_kb_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._reply_kb_panel.SetSizer(self._reply_kb_sizer)
        self._reply_kb_panel.Hide()
        root.Add(self._reply_kb_panel, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 2c. Accessible Inline Autocomplete List (Unigram-style above composer for @mentions and /commands)
        self._suggestions_list = wx.ListBox(self, style=wx.LB_SINGLE, size=(-1, 130))
        self._suggestions_list.SetName("Mention suggestions")
        self._suggestions_list.Hide()
        root.Add(self._suggestions_list, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 2d. Reply Preview Banner (hidden unless replying)
        self._reply_panel = wx.Panel(self)
        reply_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._reply_banner = wx.StaticText(self._reply_panel, label="")
        self._cancel_reply_btn = wx.Button(self._reply_panel, label="Cancel")
        self._cancel_reply_btn.SetName("Cancel reply")
        reply_sizer.Add(self._reply_banner, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        reply_sizer.Add(self._cancel_reply_btn, 0)
        self._reply_panel.SetSizer(reply_sizer)
        self._reply_panel.Hide()
        root.Add(self._reply_panel, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        # 2e. Failed Sends Bar (hidden unless this chat/topic has unsent failed messages)
        self._failed_sends: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._failed_panel = wx.Panel(self)
        failed_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._failed_label = wx.StaticText(self._failed_panel, label="")
        self._retry_failed_btn = wx.Button(self._failed_panel, label="&Retry Failed")
        self._retry_failed_btn.SetName("Retry failed message")
        self._discard_failed_btn = wx.Button(self._failed_panel, label="&Discard")
        self._discard_failed_btn.SetName("Discard failed message")
        failed_sizer.Add(self._failed_label, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        failed_sizer.Add(self._retry_failed_btn, 0, wx.RIGHT, 6)
        failed_sizer.Add(self._discard_failed_btn, 0)
        self._failed_panel.SetSizer(failed_sizer)
        self._failed_panel.Hide()
        root.Add(self._failed_panel, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)
        self._retry_failed_btn.Bind(wx.EVT_BUTTON, self._on_retry_failed_send)
        self._discard_failed_btn.Bind(wx.EVT_BUTTON, self._on_discard_failed_send)

        # 3. Single-row Unigram ChatView.xaml Composer: [Attach] [&Message:] [Input] [Voice Message / Send]
        composer = wx.BoxSizer(wx.HORIZONTAL)
        self._attach_btn = wx.Button(self, label="Attach")
        self._msg_label = wx.StaticText(self, label="&Message:")
        self._input_ctrl = wx.TextCtrl(self, style=wx.TE_MULTILINE, size=(-1, 52))
        self._input_ctrl.SetName("Message")
        self._input_ctrl.SetHint("Type a message...")
        self._voice_msg_btn = wx.Button(self, label="Voice Message")

        composer.Add(self._attach_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        composer.Add(self._msg_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        composer.Add(self._input_ctrl, 1, wx.RIGHT | wx.EXPAND, 6)
        composer.Add(self._voice_msg_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        root.Add(composer, 0, wx.ALL | wx.EXPAND, 8)

        self.SetSizer(root)

        self._back_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_back())
        self._profile_btn.Bind(wx.EVT_BUTTON, self._on_open_profile)
        self._more_btn.Bind(wx.EVT_BUTTON, self._on_more_options)
        self._e2ee_btn.Bind(wx.EVT_BUTTON, self._on_show_e2ee_key)
        self._start_bot_btn.Bind(wx.EVT_BUTTON, self._on_start_bot)
        self._join_btn.Bind(wx.EVT_BUTTON, self._on_join_chat)
        self._join_panel_btn.Bind(wx.EVT_BUTTON, self._on_join_chat)
        self._topics_btn.Bind(wx.EVT_BUTTON, self._on_open_topics)
        self._pinned_btn.Bind(wx.EVT_BUTTON, self._on_open_pinned)
        self._mentions_btn.Bind(wx.EVT_BUTTON, self._on_jump_unread_mention)
        self._reactions_btn.Bind(wx.EVT_BUTTON, self._on_jump_unread_reaction)
        self._manage_btn.Bind(wx.EVT_BUTTON, self._on_manage_group)
        self._latest_btn.Bind(wx.EVT_BUTTON, self._on_go_to_most_recent)
        self._search_btn.Bind(wx.EVT_BUTTON, self._on_search_chat)
        self._voice_call_btn.Bind(wx.EVT_BUTTON, lambda _e: self._start_call())
        self._attach_btn.Bind(wx.EVT_BUTTON, self._on_attach_file)
        self._voice_msg_btn.Bind(wx.EVT_BUTTON, self._on_send_or_voice)
        self._cancel_reply_btn.Bind(wx.EVT_BUTTON, lambda _e: self._cancel_reply())
        self._suggestions_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._accept_suggestion())
        self._suggestions_list.Bind(wx.EVT_KEY_DOWN, self._on_suggestions_key)
        self._input_ctrl.Bind(wx.EVT_TEXT, self._on_input_text)
        self._input_ctrl.Bind(wx.EVT_KEY_DOWN, self._on_input_key)

        self._msg_list.Bind(wx.EVT_KEY_DOWN, self._on_msg_list_key)
        self._msg_list.Bind(wx.EVT_CHAR, self._on_msg_list_char)
        self._msg_list.Bind(wx.EVT_CONTEXT_MENU, self._on_msg_context_menu)
        self._msg_actions_panel.Bind(wx.EVT_CHAR_HOOK, self._on_actions_char_hook)

        self._unsubs = [
            self._bus.subscribe_ui(NewMessageReceived, self._on_new_message),
            self._bus.subscribe_ui(MessageEdited, self._on_message_edited),
            self._bus.subscribe_ui(MessageSendSucceeded, self._on_message_send_succeeded),
            self._bus.subscribe_ui(MessageSendFailed, self._on_message_send_failed),
            self._bus.subscribe_ui(MessagesDeleted, self._on_messages_deleted),
            self._bus.subscribe_ui(MessageInteractionUpdated, self._on_interaction_updated),
            self._bus.subscribe_ui(ChatUpdated, self._on_chat_updated),
            self._bus.subscribe_ui(ChatOnlineCountChanged, self._on_online_count),
            self._bus.subscribe_ui(ChatActionUpdated, self._on_chat_action),
            self._bus.subscribe_ui(ChatDraftUpdated, self._on_draft_updated),
            self._bus.subscribe_ui(UserStatusChanged, self._on_user_status),
            self._bus.subscribe_ui(PlaybackStateChanged, self._on_playback_state),
            self._bus.subscribe_ui(FileDownloadProgress, self._on_file_progress),
            self._bus.subscribe_ui(RateLimited, self._on_rate_limited),
        ]

    def _on_message_viewed(self, message_id: int) -> None:
        """Mark a message as read only when the user actually focuses/navigates to it."""
        if self._chat_id is not None and message_id > 0 and self._msg_list.HasFocus():
            self._run_async(self._chat_svc.mark_all_as_read(self._chat_id, [message_id]))

    def _focus_after_actions(self) -> None:
        if self._reply_kb_panel.IsShown():
            kb_children = self._focusable(self._reply_kb_ctrls)
            if kb_children:
                kb_children[0].SetFocus()
                return
        if self._input_ctrl.IsShown():
            self._input_ctrl.SetFocus()
        else:
            self._msg_list.SetFocus()

    def _on_actions_char_hook(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code == wx.WXK_END:
            self._go_to_newest_message()
            return
        if code == wx.WXK_HOME:
            self._go_to_first_message()
            return
        if code == wx.WXK_PAGEUP:
            self._page_move(-_PAGE_STEP)
            return
        if code == wx.WXK_PAGEDOWN:
            self._page_move(_PAGE_STEP)
            return
        if code == wx.WXK_ESCAPE:
            self._msg_list.SetFocus()
            return
        children = self._action_focus_children()
        focused = wx.Window.FindFocus()
        idx = next((i for i, c in enumerate(children) if c is focused or c == focused), -1)
        if code == wx.WXK_TAB and not event.ControlDown():
            if not children:
                if event.ShiftDown():
                    self._msg_list.SetFocus()
                else:
                    self._focus_after_actions()
                return
            if event.ShiftDown():
                if idx > 0:
                    children[idx - 1].SetFocus()
                else:
                    self._msg_list.SetFocus()
            else:
                if 0 <= idx < len(children) - 1:
                    children[idx + 1].SetFocus()
                else:
                    self._focus_after_actions()
            return
        if event.GetModifiers() == wx.MOD_NONE:
            if code == wx.WXK_LEFT:
                if idx > 0:
                    children[idx - 1].SetFocus()
                # Consume at boundary so GTK cannot jump focus out to the chat list or search bar.
                return
            if code == wx.WXK_RIGHT:
                if 0 <= idx < len(children) - 1:
                    children[idx + 1].SetFocus()
                # Consume at boundary so GTK cannot jump focus to an unrelated panel.
                return
            if code == wx.WXK_UP:
                self._msg_list.SetFocus()
                return
            if code == wx.WXK_DOWN:
                self._focus_after_actions()
                return
        event.Skip()

    def _on_message_selected(self, msg: dict[str, Any] | None) -> None:
        """Rebuild native Tab-focusable links, commands, and inline buttons for the selected message."""
        reply_info = (
            self._resolve_reply_info(msg)
            if msg and msg.get("@type") != "unread_separator"
            else None
        )
        items = extract_message_interactive_items(msg, reply_info=reply_info)
        if msg and msg.get("@type") != "unread_separator":
            if (msg.get("content") or {}).get("@type") == "messageCall":
                items.append({"kind": "call_back", "label": "Call Back", "value": "call"})
            f_obj, _ = self._extract_downloadable_file(msg)
            if f_obj is not None:
                fid = int(f_obj.get("id", 0))
                local = f_obj.get("local", {})
                prog = self._msg_list._model.file_progress.get(fid)
                path = (prog.local_path if prog and prog.local_path else "") or str(local.get("path", ""))
                completed = (prog is not None and prog.is_downloading_completed) or bool(local.get("is_downloading_completed"))
                active = (prog is not None and prog.is_downloading_active) or bool(local.get("is_downloading_active"))
                if completed and path and Path(path).is_file():
                    items.append({"kind": "file_open", "label": "Open", "value": path, "file_id": fid})
                elif active and fid:
                    items.append({"kind": "file_cancel", "label": "Cancel download", "value": str(fid), "file_id": fid})
                elif fid:
                    items.append({"kind": "file_download", "label": "Download", "value": str(fid), "file_id": fid})
            fwd = msg.get("forward_info")
            if isinstance(fwd, dict):
                origin = fwd.get("origin") or {}
                otype = origin.get("@type", "")
                if otype == "messageOriginChannel":
                    fcid = int(origin.get("chat_id", 0))
                    fmid = int(origin.get("message_id", 0))
                    if fcid:
                        ftitle = self._client.chats.get(fcid, {}).get("title", f"Channel {fcid}")
                        items.append({"kind": "open_forward", "label": f"Forwarded from {ftitle}", "value": str(fcid), "chat_id": fcid, "message_id": fmid})
                elif otype == "messageOriginChat":
                    fcid = int(origin.get("sender_chat_id", 0))
                    if fcid:
                        ftitle = self._client.chats.get(fcid, {}).get("title", f"Chat {fcid}")
                        items.append({"kind": "open_forward", "label": f"Forwarded from {ftitle}", "value": str(fcid), "chat_id": fcid, "message_id": 0})
                elif otype == "messageOriginUser":
                    fuid = int(origin.get("sender_user_id", 0))
                    if fuid:
                        u = self._client.users.get(fuid, {})
                        fname = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or f"User {fuid}"
                        items.append({"kind": "open_forward", "label": f"Forwarded from {fname}", "value": str(fuid), "user_id": fuid})
        items.sort(key=lambda it: it["kind"] != "url")
        if items == self._action_items and self._msg_actions_panel.IsShown() == bool(items):
            return
        if self._msg_actions_panel.IsShown():
            focused_index = self._focused_index(self._action_ctrls)
            old_items = list(self._action_items)
        else:
            # Hidden bar: its controls are stale, nothing in it can hold focus.
            focused_index = None
            old_items = []
            self._clear_action_controls()
        plan = plan_action_panel(old_items, items, focused_index)
        self._action_ctrls = self._apply_bar_plan(
            plan,
            self._msg_actions_panel,
            self._msg_actions_sizer,
            self._action_ctrls,
            self._create_action_control,
        )
        self._action_items = [dict(slot.item) for slot in plan.slots]

    def _clear_action_controls(self) -> None:
        self._msg_actions_sizer.Clear(delete_windows=True)
        self._action_ctrls = []
        self._action_items = []

    def _focused_index(self, ctrls: list[wx.Window]) -> int | None:
        focus = wx.Window.FindFocus()
        if focus is None:
            return None
        for idx, ctrl in enumerate(ctrls):
            if ctrl is focus or ctrl == focus:
                return idx
        return None

    def _focusable(self, ctrls: list[wx.Window]) -> list[wx.Window]:
        """Controls that can take focus, in the order they are drawn."""
        out = []
        for ctrl in ctrls:
            if ctrl and ctrl.IsShown() and ctrl.AcceptsFocus():
                out.append(ctrl)
        return out

    def _action_focus_children(self) -> list[wx.Window]:
        return self._focusable(self._action_ctrls)

    def _action_label(self, item: dict[str, Any]) -> str:
        if control_class(item) == "link":
            return wx.Control.Ellipsize(
                item["label"].replace("\n", " "),
                wx.ClientDC(self),
                wx.ELLIPSIZE_MIDDLE,
                420,
            ).replace("&", "&&")
        return item["label"]

    def _create_action_control(self, index: int, item: dict[str, Any]) -> wx.Window:
        if control_class(item) == "link":
            ctrl: wx.Window = wx.adv.HyperlinkCtrl(
                self._msg_actions_panel,
                label=self._action_label(item),
                url=str(item.get("value") or "#"),
            )
            if item["kind"] == "url":
                ctrl.SetToolTip(str(item.get("value") or ""))
                ctrl.Bind(wx.EVT_KEY_DOWN, lambda e, i=index: self._link_key(e, i))
            ctrl.Bind(wx.adv.EVT_HYPERLINK, lambda _e, i=index: self._activate_action_index(i))
        else:
            ctrl = wx.Button(self._msg_actions_panel, label=self._action_label(item))
            ctrl.Bind(wx.EVT_BUTTON, lambda _e, i=index: self._activate_action_index(i))
        # The accessible name is the plain label, not the ellipsised one.
        ctrl.SetName(item["label"])
        return ctrl

    def _update_action_control(self, ctrl: wx.Window, item: dict[str, Any]) -> None:
        """Relabel a surviving control, so it is never destroyed under the user."""
        label = self._action_label(item)
        if ctrl.GetLabel() != label:
            ctrl.SetLabel(label)
        if isinstance(ctrl, wx.adv.HyperlinkCtrl):
            url = str(item.get("value") or "#")
            if ctrl.GetURL() != url:
                ctrl.SetURL(url)
            if item.get("kind") == "url":
                ctrl.SetToolTip(str(item.get("value") or ""))
        ctrl.SetName(item["label"])

    def _apply_bar_plan(
        self,
        plan: ActionPanelPlan,
        panel: wx.Panel,
        sizer: wx.Sizer,
        ctrls: list[wx.Window],
        create: Callable[[int, dict[str, Any]], wx.Window],
        *,
        flags: int = wx.RIGHT | wx.BOTTOM,
        border: int = 4,
    ) -> list[wx.Window]:
        """Apply a plan to one button bar, keeping surviving controls alive."""
        for idx in sorted(plan.drop, reverse=True):
            ctrl = ctrls[idx]
            sizer.Detach(ctrl)
            ctrl.Destroy()
        new_ctrls: list[wx.Window] = []
        for slot in plan.slots:
            if slot.action == "reuse":
                ctrl = ctrls[slot.index]
                self._update_action_control(ctrl, dict(slot.item))
            else:
                ctrl = create(slot.index, dict(slot.item))
            new_ctrls.append(ctrl)
        # Re-add in order without destroying anything: reused controls keep focus.
        sizer.Clear(delete_windows=False)
        for ctrl in new_ctrls:
            sizer.Add(ctrl, 0, flags, border)
        if new_ctrls:
            panel.Show()
        else:
            panel.Hide()
        self.Layout()
        if plan.focus_action in (FOCUS_RESTORE, FOCUS_RESTORE_SLOT) and plan.focus_index is not None:
            wx.CallAfter(self._focus_bar_control, new_ctrls, plan.focus_index)
        elif plan.focus_action == FOCUS_FALLBACK:
            wx.CallAfter(self._focus_message_list)
        return new_ctrls

    def _focus_bar_control(self, ctrls: list[wx.Window], index: int) -> None:
        if not self or not (0 <= index < len(ctrls)):
            return
        ctrl = ctrls[index]
        if ctrl and ctrl.IsShown():
            ctrl.SetFocus()

    def _focus_message_list(self) -> None:
        if self and self._msg_list:
            self._msg_list.SetFocus()

    def _activate_action_index(self, index: int) -> None:
        if 0 <= index < len(self._action_items):
            self._activate_interactive_item(self._action_items[index])

    def _link_key(self, event, index):
        item = self._action_items[index] if 0 <= index < len(self._action_items) else {}
        if event.GetKeyCode() == ord("C") and event.GetModifiers() == wx.MOD_CONTROL:
            self._put_clipboard_and_announce(item["value"], "Link address copied")
        else:
            event.Skip()

    def _open_destination(self, url):
        try:
            parts = urlsplit(url)
            if any(ord(ch) < 32 for ch in url) or parts.username is not None:
                raise ValueError
            if is_telegram_url(url):
                self._bus.publish_soon(OpenUrlRequested(url))
                return
            if parts.scheme in ("http", "https") and parts.hostname:
                if wx.LaunchDefaultBrowser(url):
                    return
            elif parts.scheme == "mailto" and parts.path:
                if wx.LaunchDefaultApplication(url):
                    return
            else:
                raise ValueError
        except (ValueError, OSError, RuntimeError):
            pass
        self._bus.publish_soon(SpeechAnnounceRequested("Cannot open this link. Check its address or default application.", True))

    def _activate_interactive_item(self, item: dict[str, Any]) -> None:
        kind = item.get("kind")
        val = str(item.get("value", ""))
        if kind == "jump_reply":
            self._jump_to_message_id(
                int(item.get("message_id", 0)),
                int(item.get("chat_id", 0)),
            )
        elif kind == "jump_unread":
            self._jump_to_first_unread()
        elif kind == "mark_read":
            self._mark_chat_as_read_from_separator()
        elif kind == "url":
            if val:
                self._open_destination(val)
        elif kind == "open_mention":
            if val:
                self._bus.publish_soon(OpenUrlRequested(f"https://t.me/{val}"))
        elif kind == "search_tag":
            if val and self._chat_id is not None:
                self._run_async(self._perform_search(self._chat_id, val))
        elif kind == "populate":
            self._updating_draft_from_remote = True
            try:
                self._input_ctrl.SetValue(val)
                self._input_ctrl.SetInsertionPointEnd()
            finally:
                self._updating_draft_from_remote = False
            self._input_ctrl.SetFocus()
        elif kind == "callback":
            if self._chat_id is not None:
                self._run_async(
                    self._send_inline_callback(self._chat_id, int(item.get("message_id", 0)), val)
                )
        elif kind == "open_forward":
            fcid = int(item.get("chat_id", 0))
            fmid = int(item.get("message_id", 0))
            fuid = int(item.get("user_id", 0))
            if fcid and self._on_open_chat is not None:
                self._on_open_chat(fcid, message_id=fmid)
            elif fuid:
                self._bus.publish_soon(OpenUrlRequested(f"tg://user?id={fuid}"))
        elif kind == "file_download":
            fid = int(item.get("file_id", 0))
            if fid:
                self._run_async(self._msg_svc.start_download_file(fid))
        elif kind == "file_cancel":
            fid = int(item.get("file_id", 0))
            if fid:
                self._msg_list._model.file_progress.pop(fid, None)
                raw_msg = self._msg_list.get_selected_raw_message()
                if raw_msg is not None:
                    f_obj, _ = self._extract_downloadable_file(raw_msg)
                    if f_obj is not None:
                        f_obj.setdefault("local", {})["is_downloading_active"] = False
                self._run_async(self._msg_svc.pause_download(fid))
                self._on_message_selected(raw_msg)
        elif kind == "file_open":
            if val and Path(val).is_file():
                _safe_launch_local_file(self, val)
        elif kind == "call_back":
            self._start_call()
        elif kind == "copy":
            if val and wx.TheClipboard.Open():
                try:
                    wx.TheClipboard.SetData(wx.TextDataObject(val))
                finally:
                    wx.TheClipboard.Close()
                self._run_async(self._bus.publish(SpeechAnnounceRequested("Copied", False)))
        else:
            self._run_async(
                self._bus.publish(SpeechAnnounceRequested(f"Unsupported button: {val}", True))
            )

    async def _send_inline_callback(self, chat_id: int, message_id: int, data_b64: str) -> None:
        try:
            res = await self._msg_svc.click_inline_button(chat_id, message_id, data_b64)
            text = str(res.get("text", "")).strip()
            if text:
                await self._bus.publish(SpeechAnnounceRequested(text, True))
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Button error. {plain(err)}", True))

    def close_current_chat(self) -> None:
        self.jump_history.clear()
        self._inline_seq += 1
        self._mention_seq += 1
        self._chat_search_seq = getattr(self, "_chat_search_seq", 0) + 1
        self._jump_speech_seq = getattr(self, "_jump_speech_seq", 0) + 1
        self._comments_seq = getattr(self, "_comments_seq", 0) + 1
        if self._inline_timer and self._inline_timer.IsRunning():
            self._inline_timer.Stop()
        if self._mention_timer and self._mention_timer.IsRunning():
            self._mention_timer.Stop()
        self._hide_suggestions()
        self._pending_mentions.clear()
        if self._draft_timer is not None and self._draft_timer.IsRunning():
            self._draft_timer.Stop()
        if self._chat_id is not None:
            cid = self._chat_id
            tid = self._message_thread_id
            text = self._input_ctrl.GetValue()
            self._run_async(
                self._chat_svc.set_chat_draft(
                    cid, text, self._reply_to_id, message_thread_id=tid
                )
            )
            self._run_async(self._chat_svc.close_chat(cid))
            self._chat_id = None
            self._message_thread_id = 0

    def open_chat(
        self,
        chat_id: int,
        *,
        message_thread_id: int = 0,
        message_id: int = 0,
        topic_kind: str = "forum",
    ) -> None:
        same = (
            self._chat_id == chat_id
            and self._message_thread_id == message_thread_id
            and getattr(self, "_topic_kind", "forum") == topic_kind
            and message_id <= 0
        )
        if not same and self._audio_svc.is_recording:
            if (
                wx.MessageBox(
                    "A voice recording is active. Discard it and switch conversations?",
                    "Active Recording",
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                    self,
                )
                != wx.YES
            ):
                return
            self._cancel_voice_recording()
        if self._chat_id is not None and not same:
            self._remember_anchor()
            self.close_current_chat()
        if same:
            if self._join_panel_btn.IsShownOnScreen():
                self._join_panel_btn.SetFocus()
            else:
                self._focus_open_target()
            return
        self._chat_id = chat_id
        self._message_thread_id = message_thread_id
        self._topic_kind = topic_kind
        self._reply_to_id = 0
        self._reply_quote = ""
        self._selected_ids.clear()
        self._reply_cache.clear()
        self._pending_reply_fetches.clear()
        self._active_action = ""
        self._bot_commands = []
        self._bot_user_id = 0
        self._pending_mentions.clear()
        self._viewer_counts.clear()
        self._pinned_btn.SetLabel("Pinned Messages")
        self._pinned_btn.SetName("Open pinned messages list")
        self._hide_suggestions()
        self._update_reply_keyboard(None)
        self._reply_panel.Hide()
        self._msg_label.SetLabel("&Message:")
        self._loading_older = False
        self._older_exhausted = False
        self._loading_newer = False
        self._newer_exhausted = False
        self._pending_jump = 0
        self._pending_newer_count = 0
        self._msg_list.set_messages([], select_last=False)
        self._refresh_failed_sends_bar()

        # Load existing cloud draft synced from phone/other devices
        chat = self._client.chats.get(chat_id, {})
        self._read_outbox = int(chat.get("last_read_outbox_message_id") or 0)
        self._input_ctrl.ChangeValue(read_draft(chat.get("draft_message")))
        self._sync_send_voice_button()

        self._update_header()
        can_join, is_channel, title = self._can_join_current_chat()
        if can_join and not is_channel:
            self._join_panel_btn.SetFocus()
            self._bus.publish_soon(
                SpeechAnnounceRequested(f"Not a member of {title}. Press Join to enter.", True)
            )
        else:
            self._run_async(self._load_chat(chat_id, target_message_id=message_id))
            self._run_async(self._load_bot_commands(chat_id))
            self._run_async(self._refresh_pinned_bar(chat_id))
            if message_id <= 0:
                self._focus_open_target()

    async def _refresh_pinned_bar(self, chat_id: int) -> None:
        fetch = getattr(self._chat_svc, "get_pinned_messages", None)
        if not callable(fetch):
            return
        try:
            msgs = await fetch(chat_id, limit=5)
            wx.CallAfter(self._apply_pinned_preview, chat_id, list(msgs or ()))
        except Exception:
            pass

    @staticmethod
    def _set_label_if_changed(ctrl: wx.Window, label: str) -> bool:
        if ctrl.GetLabel() != label:
            ctrl.SetLabel(label)
            return True
        return False

    @staticmethod
    def _set_name_if_changed(ctrl: wx.Window, name: str) -> bool:
        if ctrl.GetName() != name:
            ctrl.SetName(name)
            return True
        return False

    @staticmethod
    def _set_hint_if_changed(ctrl: wx.TextCtrl, hint: str) -> bool:
        if ctrl.GetHint() != hint:
            ctrl.SetHint(hint)
            return True
        return False

    @staticmethod
    def _show_if_changed(ctrl: wx.Window, shown: bool) -> bool:
        if bool(ctrl.IsShown()) != bool(shown):
            ctrl.Show(shown)
            return True
        return False

    @staticmethod
    def _enable_if_changed(ctrl: wx.Window, enabled: bool) -> bool:
        if bool(ctrl.IsEnabled()) != bool(enabled):
            ctrl.Enable(enabled)
            return True
        return False

    def _apply_pinned_preview(self, chat_id: int, msgs: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted() or chat_id != self._chat_id:
            return
        if not msgs:
            changed = self._set_label_if_changed(self._pinned_btn, "Pinned Messages")
            self._set_name_if_changed(self._pinned_btn, "Open pinned messages list (none)")
            if changed:
                self._pinned_bar.Layout()
                self.Layout()
            return
        latest = msgs[0]
        preview = format_message_preview(latest, max_len=60) or "Message"
        sender = self._get_sender_name(latest)
        snippet = f"{sender}: {preview}" if sender else preview
        label = f"Pinned: {snippet}"
        changed = self._set_label_if_changed(self._pinned_btn, label)
        self._set_name_if_changed(
            self._pinned_btn, f"Pinned message, {snippet}. Activate to view all pinned messages"
        )
        if changed:
            self._pinned_bar.Layout()
            self.Layout()

    async def _load_bot_commands(self, chat_id: int) -> None:
        chat = self._client.chats.get(chat_id, {})
        ctype = chat.get("type", {})
        tname = ctype.get("@type", "")
        cmds: list[tuple[str, str]] = []
        bot_uid = 0
        try:
            if tname == "chatTypePrivate":
                uid = int(ctype.get("user_id", 0))
                if uid:
                    user = self._client.users.get(uid, {})
                    full = await self._chat_svc.get_user_full_info(uid)
                    bot_info = full.get("bot_info")
                    if bot_info or user.get("type", {}).get("@type") == "userTypeBot":
                        bot_uid = uid
                    for c in (bot_info or {}).get("commands", ()):
                        cmds.append((str(c.get("command", "")), str(c.get("description", ""))))
            elif tname == "chatTypeSupergroup":
                sg_id = int(ctype.get("supergroup_id", 0))
                full = await self._chat_svc.get_supergroup_full_info(sg_id)
                for bc in full.get("bot_commands", ()):
                    for c in bc.get("commands", ()):
                        cmds.append((str(c.get("command", "")), str(c.get("description", ""))))
            elif tname == "chatTypeBasicGroup":
                bg_id = int(ctype.get("basic_group_id", 0))
                full = await self._chat_svc.get_basic_group_full_info(bg_id)
                for bc in full.get("bot_commands", ()):
                    for c in bc.get("commands", ()):
                        cmds.append((str(c.get("command", "")), str(c.get("description", ""))))
        except Exception:
            pass
        wx.CallAfter(self._apply_bot_commands, chat_id, bot_uid, cmds)

    def _apply_bot_commands(self, chat_id: int, bot_uid: int, cmds: list[tuple[str, str]]) -> None:
        if not self or self.IsBeingDeleted() or chat_id != self._chat_id:
            return
        self._bot_user_id = bot_uid
        self._bot_commands = cmds
        need_layout = self._show_if_changed(
            self._start_bot_btn, bot_uid > 0 and len(self._msg_list._model.messages) == 0
        )
        pinned_bar_shown = (
            self._pinned_btn.IsShown()
            or self._join_btn.IsShown()
            or self._start_bot_btn.IsShown()
        )
        need_layout = self._show_if_changed(self._pinned_bar, pinned_bar_shown) or need_layout
        if need_layout:
            if pinned_bar_shown:
                self._pinned_bar.Layout()
            self.Layout()

    async def _load_chat(self, chat_id: int, target_message_id: int = 0) -> None:
        await self._chat_svc.open_chat(chat_id)
        chat = self._client.chats.get(chat_id, {})
        unread_count = int(chat.get("unread_count", 0))
        last_read_id = int(chat.get("last_read_inbox_message_id", 0))

        collected: list[dict[str, Any]] = []
        seen_ids: set[int] = set()

        if target_message_id > 0:
            batch = await self._history_page(
                chat_id, from_message_id=target_message_id, offset=-25, limit=50
            )
            if not any(int(m.get("id", -1)) == target_message_id for m in batch):
                try:
                    target_msg = await self._msg_svc.get_message(chat_id, target_message_id)
                    batch = await self._history_page(
                        chat_id, from_message_id=target_message_id, offset=-25, limit=50
                    )
                    if target_msg and not any(
                        int(m.get("id", -1)) == target_message_id for m in batch
                    ):
                        batch.append(target_msg)
                except Exception:
                    pass
            collected.extend(batch)
        if not collected and unread_count > 0 and last_read_id > 0:
            # Fetch messages around the unread boundary so we drop right at the first unread message
            batch = await self._gateway_history_around(chat_id, last_read_id)
            collected.extend(batch)
        elif not collected:
            collected = await self._fetch_latest_messages(chat_id)

        ordered = sorted(collected, key=lambda m: int(m["id"]))
        select_idx: int | None = None
        if target_message_id > 0 and ordered:
            select_idx = next(
                (i for i, m in enumerate(ordered) if int(m.get("id", -1)) == target_message_id),
                None,
            )
        if target_message_id <= 0 and select_idx is None and unread_count > 0 and last_read_id > 0 and ordered:
            # Insert "--- Unread Messages ---" separator right after last_read_id
            insert_at = next(
                (i for i, m in enumerate(ordered) if int(m["id"]) > last_read_id),
                len(ordered),
            )
            sep = {"id": -1, "@type": "unread_separator", "unread_count": unread_count}
            ordered.insert(insert_at, sep)
            select_idx = insert_at

        wx.CallAfter(
            self._apply_initial_messages,
            chat_id,
            ordered,
            select_idx,
            target_message_id > 0,
            target_message_id,
        )

    def _apply_initial_messages(
        self,
        chat_id: int,
        ordered: list[dict[str, Any]],
        select_idx: int | None,
        focus_message_list: bool = False,
        jump_to: int = 0,
        skip_anchor: bool = False,
    ) -> None:
        if chat_id != self._chat_id:
            return
        self._msg_list.set_messages(
            ordered,
            select_last=(select_idx is None),
            select_index=select_idx,
        )
        # A window loaded from the newest page holds nothing back any more.
        self._clear_newer_pending()
        self._prefetch_missing_replies(ordered)
        # A jump to a specific message (or to the newest message) outranks the
        # remembered position: the anchor is where he was reading, and he has
        # just asked to go somewhere else. Restoring it here is what made
        # clicking a reply header do nothing, because the row he was on was
        # inside the new window too.
        if not skip_anchor and jump_to <= 0:
            if self._restore_anchor(chat_id, ordered):
                select_idx = self._msg_list.get_selected_index()
        elif jump_to > 0 and select_idx is None:
            # The window came back without the message he asked for, which means
            # it is gone rather than merely unloaded. Say so instead of landing
            # him somewhere he did not ask to be.
            select_idx = self._msg_list.get_selected_index()
            self._bus.publish_soon(
                SpeechAnnounceRequested("That message is no longer available.", True)
            )
        self._start_bot_btn.Show(self._bot_user_id > 0 and len(ordered) == 0)
        if ordered:
            for m in reversed(ordered):
                if m.get("reply_markup", {}).get("@type") == "replyMarkupShowKeyboard":
                    self._update_reply_keyboard(m["reply_markup"])
                    break
        self.Layout()
        if focus_message_list and select_idx is not None and 0 <= select_idx < len(ordered):
            self._focus_message_row(select_idx)
        elif not focus_message_list:
            focus = wx.Window.FindFocus()
            if focus is None or not self.IsDescendant(focus):
                # The composer was hidden or disabled while the chat loaded, so
                # whatever focus we set on open no longer exists.
                self._focus_open_target()

    async def _fetch_latest_messages(self, chat_id: int) -> list[dict[str, Any]]:
        """Fetch up to 30 of the most recent messages in *chat_id*."""
        collected: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        from_id = 0
        for _ in range(5):
            batch = await self._msg_svc.get_chat_history(
                chat_id, from_message_id=from_id, limit=30
            )
            if not batch:
                break
            added = 0
            for m in batch:
                mid = int(m["id"])
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    collected.append(m)
                    added += 1
            if len(collected) >= 30 or added == 0:
                break
            from_id = int(batch[-1]["id"])
        return collected

    def _on_go_to_most_recent(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        chat_id = self._chat_id
        self._run_async(self._jump_to_most_recent(chat_id))

    async def _jump_to_most_recent(self, chat_id: int) -> None:
        """Reload the latest messages and focus the most recent message."""
        latest = await self._fetch_latest_messages(chat_id)
        ordered = sorted(latest, key=lambda m: int(m["id"]))
        select_idx = len(ordered) - 1 if ordered else None
        wx.CallAfter(self._apply_initial_messages, chat_id, ordered, select_idx, True, 0, True)

    async def _gateway_history_around(self, chat_id: int, last_read_id: int) -> list[dict[str, Any]]:
        seen: dict[int, dict[str, Any]] = {}
        for offset in (-25, 0):
            batch = await self._msg_svc.get_chat_history(
                chat_id, from_message_id=last_read_id, offset=offset, limit=40
            )
            for m in batch:
                seen[int(m["id"])] = m
        return list(seen.values())

    def _remember_anchor(self) -> None:
        """Store the message under the cursor and where it sat in the viewport."""
        prefs = self._preferences
        if prefs is None or self._chat_id is None:
            return
        anchors = getattr(prefs, "chat_anchors", None)
        if anchors is None:
            return
        metrics = self._msg_list.cursor_metrics()
        if metrics is None:
            return
        _, idx, _, cursor_top = metrics
        message_id = int(self._msg_list._model.messages[idx].get("id", 0) or 0)
        if message_id <= 0:
            return
        anchors[str(self._chat_id)] = [message_id, int(cursor_top)]
        if self._save_preferences is not None:
            self._save_preferences()

    def _restore_anchor(self, chat_id: int, ordered: list[dict[str, Any]]) -> bool:
        """Put the user back where they were reading, if it is still useful."""
        prefs = self._preferences
        if prefs is None:
            return False
        anchors = getattr(prefs, "chat_anchors", None)
        entry = anchor_entry(anchors, chat_id)
        if entry is None:
            return False
        anchor_id, _offset = entry
        chat = self._client.chats.get(chat_id, {}) or {}
        last_read = int(chat.get("last_read_inbox_message_id", 0) or 0)
        if is_stale(anchor_id, last_read):
            anchors.pop(str(chat_id), None)
            if self._save_preferences is not None:
                self._save_preferences()
            return False
        row = anchor_row(ordered, anchor_id)
        if row is None:
            return False
        self._msg_list.select_row(row)
        self._msg_list.ensure_visible_row(row)
        return True

    def _on_reach_top(self) -> None:
        if self._chat_id is None or self._loading_older or self._older_exhausted:
            return
        oldest = self._msg_list.oldest_message_id()
        if oldest <= 0:
            return
        self._loading_older = True
        self._run_async(self._load_older(self._chat_id, oldest))

    def _check_edges(self, *, force: bool = False) -> None:
        """Ask for a page when either end is within the pixel threshold."""
        if self._chat_id is None:
            return
        now = time.monotonic()
        if not force and now - self._last_edge_check < _EDGE_CHECK_THROTTLE_S:
            return
        self._last_edge_check = now
        metrics = self._msg_list.cursor_metrics()
        if metrics is None:
            return
        count, idx, row_height, cursor_top = metrics
        want_older, want_newer = needs_more(
            count=count,
            cursor_row=idx,
            row_height=row_height,
            cursor_top=cursor_top,
            viewport_px=self._msg_list.GetClientSize().height,
        )
        if want_older:
            self._on_reach_top()
        if want_newer:
            self._on_reach_bottom()

    def _on_reach_bottom(self) -> None:
        """Fetch the messages newer than the loaded window, before the cursor stops.

        The list only ever extended backwards, so a chat opened at the unread
        boundary ended short of the newest message and Down went into a wall
        with no request behind it.
        """
        if self._chat_id is None or self._loading_newer or self._newer_exhausted:
            return
        messages = self._msg_list._model.messages
        chat = self._client.chats.get(self._chat_id, {}) or {}
        newest_known = int((chat.get("last_message") or {}).get("id", 0) or 0)
        if not needs_newest_fetch(messages, newest_known):
            self._newer_exhausted = True
            return
        newest_loaded = newest_loaded_id(messages)
        if newest_loaded <= 0:
            return
        self._loading_newer = True
        self._run_async(self._load_newer(self._chat_id, newest_loaded))

    async def _history_page(
        self,
        chat_id: int,
        *,
        from_message_id: int = 0,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        tid = self._message_thread_id
        if tid > 0 and hasattr(self._msg_svc, "get_topic_history"):
            return await self._msg_svc.get_topic_history(
                chat_id,
                tid,
                topic_kind=getattr(self, "_topic_kind", "forum"),
                from_message_id=from_message_id,
                offset=offset,
                limit=limit,
            )
        return await self._msg_svc.get_chat_history(
            chat_id,
            from_message_id=from_message_id,
            offset=offset,
            limit=limit,
        )

    async def _load_newer(self, chat_id: int, from_message_id: int) -> None:
        try:
            page = await self._history_page(
                chat_id,
                from_message_id=from_message_id,
                offset=_NEWER_OFFSET,
                limit=_PAGE_SIZE,
            )
            fresh = [m for m in page if int(m.get("id", 0)) > from_message_id]
            if not fresh:
                # TDLib chose to return nothing usable for that window. Fall
                # back to the newest page so a fetch always moves the window
                # forward instead of dribbling.
                page = await self._history_page(
                    chat_id, from_message_id=0, limit=_PAGE_SIZE
                )
                fresh = [m for m in page if int(m.get("id", 0)) > from_message_id]
            wx.CallAfter(self._apply_newer, chat_id, sorted(fresh, key=lambda m: int(m["id"])))
        finally:
            self._loading_newer = False

    def _apply_newer(self, chat_id: int, newer: list[dict[str, Any]]) -> None:
        if chat_id != self._chat_id:
            return
        present = {m["id"] for m in self._msg_list._model.messages}
        fresh = [m for m in newer if m["id"] not in present]
        if not fresh:
            self._newer_exhausted = True
            return
        self._msg_list.append_messages(fresh)
        self._prefetch_missing_replies(fresh)
        self._continue_pending_direction()
        self._clear_newer_pending()
        wx.CallAfter(self._check_edges, force=True)

    async def _load_older(self, chat_id: int, from_message_id: int) -> None:
        try:
            older = await self._history_page(
                chat_id, from_message_id=from_message_id, limit=_PAGE_SIZE
            )
            wx.CallAfter(self._apply_older, chat_id, list(reversed(older)))
        finally:
            self._loading_older = False

    def _apply_older(self, chat_id: int, older: list[dict[str, Any]]) -> None:
        if chat_id != self._chat_id:
            return
        present = {m["id"] for m in self._msg_list._model.messages}
        fresh = [m for m in older if m["id"] not in present]
        if not fresh:
            # The top of the history has been reached; stop asking for more.
            self._older_exhausted = True
            return
        self._msg_list.prepend_messages(fresh)
        self._prefetch_missing_replies(fresh)
        self._continue_pending_direction()
        wx.CallAfter(self._check_edges, force=True)

    def _update_header(self) -> None:
        if self._chat_id is None:
            return
        chat = self._client.chats.get(self._chat_id, {})
        title = chat.get("title", f"Chat {self._chat_id}")
        ctype = chat.get("type", {})
        ctype_name = ctype.get("@type", "")
        parts: list[str] = []

        if ctype_name == "chatTypePrivate":
            uid = int(ctype["user_id"])
            user = self._client.users.get(uid, {})
            parts.append(format_user_status(user.get("status")))
        elif ctype_name == "chatTypeSecret":
            parts.append("🔒 100% End-to-End Encrypted")
        elif ctype_name == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype["supergroup_id"]), {})
            mcount = int(sg.get("member_count", 0))
            if sg.get("is_channel"):
                if mcount:
                    parts.append(f"{mcount} subscribers")
            else:
                if mcount:
                    parts.append(f"{mcount} members")
                if online := self._client.online_counts.get(self._chat_id):
                    parts.append(f"{online} online")
        elif ctype_name == "chatTypeBasicGroup":
            bg = self._client.basic_groups.get(int(ctype["basic_group_id"]), {})
            if mcount := int(bg.get("member_count", 0)):
                parts.append(f"{mcount} members")
            if online := self._client.online_counts.get(self._chat_id):
                parts.append(f"{online} online")

        if self._active_action:
            parts.append(self._active_action)

        subtitle = f" — {', '.join(parts)}" if parts else ""
        need_layout = self._set_label_if_changed(self._profile_btn, f"{title}{subtitle}")
        self._set_name_if_changed(self._profile_btn, f"Chat info: {title}{subtitle}")
        is_group = ctype_name in ("chatTypeBasicGroup", "chatTypeSupergroup")
        is_forum = False
        can_join, is_channel, title_str = self._can_join_current_chat()
        if ctype_name == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype["supergroup_id"]), {})
            is_forum = bool(sg.get("is_forum", False))
        need_layout = self._show_if_changed(self._join_btn, can_join) or need_layout
        hide_group_body = can_join and not is_channel
        if hide_group_body:
            need_layout = (
                self._set_label_if_changed(
                    self._join_prompt,
                    f"You are not a member of {title_str}. Join to view messages and participate.",
                )
                or need_layout
            )
            self._set_label_if_changed(self._join_panel_btn, "Join Group")
        need_layout = self._show_if_changed(self._join_panel, hide_group_body) or need_layout
        need_layout = self._show_if_changed(self._msg_list, not hide_group_body) or need_layout
        if hide_group_body:
            need_layout = self._show_if_changed(self._msg_actions_panel, False) or need_layout
            need_layout = self._show_if_changed(self._reply_kb_panel, False) or need_layout
            self._hide_suggestions()
            need_layout = self._show_if_changed(self._reply_panel, False) or need_layout
        show_composer = not can_join
        for ctrl in (
            self._msg_label,
            self._input_ctrl,
            self._attach_btn,
            self._voice_msg_btn,
        ):
            need_layout = self._show_if_changed(ctrl, show_composer) or need_layout
        restriction = self._composer_restriction_reason() if show_composer else ""
        can_type = not bool(restriction)
        for ctrl in (
            self._input_ctrl,
            self._attach_btn,
            self._voice_msg_btn,
        ):
            self._enable_if_changed(ctrl, can_type)
        self._set_hint_if_changed(self._input_ctrl, restriction if restriction else "Type a message...")
        need_layout = self._show_if_changed(self._topics_btn, False) or need_layout
        need_layout = self._show_if_changed(self._e2ee_btn, False) or need_layout
        need_layout = self._show_if_changed(self._manage_btn, False) or need_layout
        need_layout = self._show_if_changed(self._pinned_btn, not hide_group_body) or need_layout
        pinned_bar_shown = (
            self._pinned_btn.IsShown()
            or self._join_btn.IsShown()
            or self._start_bot_btn.IsShown()
        )
        pinned_changed = self._show_if_changed(self._pinned_bar, pinned_bar_shown)
        need_layout = pinned_changed or need_layout
        unread_mentions = int(chat.get("unread_mention_count", 0) or 0)
        unread_reactions = int(chat.get("unread_reaction_count", 0) or 0)
        need_layout = (
            self._set_label_if_changed(self._mentions_btn, f"@ Mentions ({unread_mentions})")
            or need_layout
        )
        self._set_name_if_changed(
            self._mentions_btn, f"Jump to unread mention, {unread_mentions} unread"
        )
        need_layout = (
            self._show_if_changed(self._mentions_btn, unread_mentions > 0 and not hide_group_body)
            or need_layout
        )
        need_layout = (
            self._set_label_if_changed(
                self._reactions_btn, f"♥ Next Reaction ({unread_reactions})"
            )
            or need_layout
        )
        self._set_name_if_changed(
            self._reactions_btn, f"Jump to next unread reaction, {unread_reactions} unread"
        )
        need_layout = (
            self._show_if_changed(
                self._reactions_btn, unread_reactions > 0 and not hide_group_body
            )
            or need_layout
        )
        need_layout = self._show_if_changed(self._latest_btn, not hide_group_body) or need_layout
        jump_changed = self._sync_jump_bar_visibility()
        need_layout = jump_changed or need_layout
        need_layout = self._show_if_changed(self._search_btn, not hide_group_body) or need_layout
        need_layout = (
            self._show_if_changed(
                self._voice_call_btn,
                (not hide_group_body) and self._chat_svc.can_start_or_join_call(self._chat_id),
            )
            or need_layout
        )
        if need_layout:
            if pinned_bar_shown:
                self._pinned_bar.Layout()
            self.Layout()

    def _on_more_options(self, _event: wx.CommandEvent | None = None) -> None:
        if self._chat_id is None:
            return
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type") or {}
        ctype_name = str(ctype.get("@type", ""))
        is_group = ctype_name in ("chatTypeBasicGroup", "chatTypeSupergroup")
        is_channel = False
        is_forum = False
        is_public_supergroup = False
        can_manage_group = False
        if ctype_name == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
            is_channel = bool(sg.get("is_channel", False))
            is_forum = bool(sg.get("is_forum", False))
            usernames = sg.get("usernames") or {}
            is_public_supergroup = bool(
                usernames.get("editable_username") or (usernames.get("active_usernames") or [])
            )
            st_type = str((sg.get("status") or {}).get("@type", ""))
            can_manage_group = st_type in ("chatMemberStatusCreator", "chatMemberStatusAdministrator")
        elif ctype_name == "chatTypeBasicGroup":
            bg = self._client.basic_groups.get(int(ctype.get("basic_group_id", 0)), {})
            st_type = str((bg.get("status") or {}).get("@type", ""))
            can_manage_group = st_type in ("chatMemberStatusCreator", "chatMemberStatusAdministrator")
        can_join, _, _ = self._can_join_current_chat()
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0) or 0) > 0

        menu = wx.Menu()
        if is_group and not can_join and can_manage_group:
            lbl = "&Manage / Edit Channel..." if is_channel else "&Manage / Edit Group..."
            m_manage = menu.Append(wx.ID_ANY, lbl)
            menu.Bind(wx.EVT_MENU, self._on_manage_group, m_manage)
        if is_forum and not can_join:
            m_topics = menu.Append(wx.ID_ANY, "&Topics...")
            menu.Bind(wx.EVT_MENU, self._on_open_topics, m_topics)
        if not (can_join and not is_channel):
            m_pinned = menu.Append(wx.ID_ANY, "&Pinned Messages...")
            menu.Bind(wx.EVT_MENU, self._on_open_pinned, m_pinned)
        if can_join:
            m_join = menu.Append(wx.ID_ANY, "&Join Channel" if is_channel else "&Join Group")
            menu.Bind(wx.EVT_MENU, self._on_join_chat, m_join)
        if self._bot_user_id > 0:
            m_bot = menu.Append(wx.ID_ANY, "Start &Bot")
            menu.Bind(wx.EVT_MENU, self._on_start_bot, m_bot)
        if ctype_name == "chatTypeSecret":
            m_e2ee = menu.Append(wx.ID_ANY, "&Encryption Key && Timer...")
            menu.Bind(wx.EVT_MENU, self._on_show_e2ee_key, m_e2ee)

        m_profile = menu.Append(wx.ID_ANY, "Chat &Info / Profile...")
        menu.Bind(wx.EVT_MENU, self._on_open_profile, m_profile)
        m_search = menu.Append(wx.ID_ANY, "&Search in Chat...")
        menu.Bind(wx.EVT_MENU, self._on_search_chat, m_search)
        if self._chat_svc.can_start_or_join_call(self._chat_id):
            m_call = menu.Append(wx.ID_ANY, "&Call")
            menu.Bind(wx.EVT_MENU, lambda _e: self._start_call(), m_call)

        menu.AppendSeparator()
        m_mute = menu.Append(
            wx.ID_ANY, "&Unmute Notifications" if muted else "&Mute Notifications"
        )
        menu.Bind(wx.EVT_MENU, self._on_toggle_mute_current, m_mute)
        if not can_join and not is_channel and not is_public_supergroup:
            m_clear = menu.Append(wx.ID_ANY, "&Clear Chat History...")
            menu.Bind(wx.EVT_MENU, self._on_clear_current_history, m_clear)
        if is_group and not can_join:
            m_leave = menu.Append(
                wx.ID_ANY, "&Leave Channel..." if is_channel else "&Leave Group..."
            )
            menu.Bind(wx.EVT_MENU, self._on_leave_current_chat, m_leave)

        popup_menu_at(self._more_btn, menu, from_button=True)

    def _on_toggle_mute_current(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        chat = self._client.chats.get(self._chat_id, {})
        muted = int(chat.get("notification_settings", {}).get("mute_for", 0) or 0) > 0
        self._run_async(
            self._chat_svc.set_chat_notification_settings(
                self._chat_id, 0 if muted else 2147483647
            )
        )
        self._bus.publish_soon(
            SpeechAnnounceRequested(
                "Notifications unmuted" if muted else "Notifications muted", True
            )
        )

    def _on_clear_current_history(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        if (
            wx.MessageBox(
                "Clear all chat history?",
                "Clear History",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            == wx.YES
        ):
            self._run_async(self._clear_history_async(self._chat_id))

    async def _clear_history_async(self, chat_id: int) -> None:
        try:
            await self._chat_svc.delete_chat_history(chat_id, remove_from_chat_list=False)
            await self._bus.publish(SpeechAnnounceRequested("Chat history cleared", True))
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not clear history. {plain(exc)}", True)
            )

    def _on_leave_current_chat(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        if (
            wx.MessageBox(
                "Leave this group or channel?",
                "Leave Chat",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            == wx.YES
        ):
            self._run_async(self._leave_chat_async(self._chat_id))

    async def _leave_chat_async(self, chat_id: int) -> None:
        try:
            await self._chat_svc.leave_chat(chat_id)
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Could not leave chat. {plain(exc)}", True)
            )
            return
        wx.CallAfter(self._finish_leave_chat)

    def _finish_leave_chat(self) -> None:
        if self and not self.IsBeingDeleted():
            self._on_back()

    def _sync_jump_bar_visibility(self) -> bool:
        any_shown = (
            self._mentions_btn.IsShown()
            or self._reactions_btn.IsShown()
            or self._latest_btn.IsShown()
        )
        changed = self._show_if_changed(self._jump_bar, any_shown)
        if changed and any_shown:
            self._jump_bar.Layout()
        return changed

    def _can_join_current_chat(self) -> tuple[bool, bool, str]:
        if self._chat_id is None:
            return False, False, ""
        chat = self._client.chats.get(self._chat_id, {})
        title = str(chat.get("title", "this chat"))
        ctype = chat.get("type", {})
        if ctype.get("@type") == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
            status_type = sg.get("status", {}).get("@type", "")
            is_channel = bool(sg.get("is_channel", False))
            return status_type == "chatMemberStatusLeft", is_channel, title
        return False, False, title

    def _focus_open_target(self) -> None:
        """Put keyboard focus where it can actually be used in this chat.

        Read-only, restricted and banned all end the same way: the composer is
        shown but disabled, or hidden behind the join prompt, so it cannot take
        focus. The message list always can.
        """
        target = open_focus_target(
            composer_shown=self._input_ctrl.IsShown(),
            composer_enabled=self._input_ctrl.IsEnabled(),
            join_prompt_shown=self._join_panel.IsShown(),
        )
        if target == "composer":
            self._input_ctrl.SetFocus()
        else:
            self._msg_list.SetFocus()

    def _composer_restriction_reason(self) -> str:
        if self._chat_id is None:
            return ""
        chat = self._client.chats.get(self._chat_id, {})
        perms = chat.get("permissions", {})
        ctype = chat.get("type", {})
        if ctype.get("@type") == "chatTypeSupergroup":
            sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
            status = sg.get("status", {})
            stype = status.get("@type", "")
            if sg.get("is_channel") and stype not in (
                "chatMemberStatusCreator",
                "chatMemberStatusAdministrator",
            ):
                return "This channel is read-only."
            if stype == "chatMemberStatusBanned":
                # Banned is as read-only as it gets, and it used to leave the
                # composer enabled and focus on a field he could not use.
                return "You cannot send messages in this group."
            if stype == "chatMemberStatusRestricted" and not status.get("permissions", {}).get(
                "can_send_basic_messages", True
            ):
                return "You are restricted from sending messages here."
            if stype == "chatMemberStatusMember" and not perms.get("can_send_basic_messages", True):
                return "Sending messages is disabled in this group."
        slow_wait = float(chat.get("slow_mode_delay_expires_in", 0) or 0)
        if slow_wait > 0:
            return f"Slow mode: wait {int(round(slow_wait))}s before sending."
        return ""

    def _on_show_e2ee_key(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        if ctype.get("@type") != "chatTypeSecret":
            return
        sc_id = int(ctype.get("secret_chat_id", 0))
        sc = self._client.secret_chats.get(sc_id, {})
        sc_state = (sc.get("state") or {}).get("@type", "")
        state_label = {
            "secretChatStatePending": "Pending (waiting for peer to come online)",
            "secretChatStateReady": "Active (100% End-to-End Encrypted)",
            "secretChatStateClosed": "Closed",
        }.get(sc_state, "End-to-End Encrypted")
        key_hash = str(sc.get("key_hash", ""))
        fp = self._secret_svc.format_key_fingerprint(key_hash) if key_hash else "Pending key exchange..."
        ttl = int(chat.get("message_auto_delete_time", 0))

        ttl_options = [
            ("Off (0s)", 0),
            ("5 seconds", 5),
            ("1 minute", 60),
            ("1 hour", 3600),
            ("1 day", 86400),
            ("1 week", 604800),
            ("Close Secret Chat", -1),
        ]
        dlg = wx.SingleChoiceDialog(
            self,
            f"🔒 {state_label}\n\nKey Fingerprint:\n{fp}\n\n"
            f"Current Self-Destruct Timer: {ttl}s\nSelect new timer or Close Secret Chat:",
            "Secret Chat — Encryption & Timer",
            [opt[0] for opt in ttl_options],
        )
        if dlg.ShowModal() == wx.ID_OK:
            choice = ttl_options[dlg.GetSelection()][1]
            if choice == -1:
                self._run_async(self._secret_svc.close_secret_chat(sc_id))
                self._on_back()
            else:
                self._run_async(self._secret_svc.set_auto_delete_time(self._chat_id, choice))
        dlg.Destroy()

    def _on_chat_updated(self, event: ChatUpdated) -> None:
        if event.chat_id == self._chat_id:
            chat = self._client.chats.get(event.chat_id, {})
            mentions = int(chat.get("unread_mention_count") or 0)
            reactions = int(chat.get("unread_reaction_count") or 0)
            changed = False
            for button, label, count, a11y_prefix in (
                (self._mentions_btn, "@ Mentions", mentions, "Jump to unread mention"),
                (self._reactions_btn, "♥ Next Reaction", reactions, "Jump to next unread reaction"),
            ):
                text = f"{label} ({count})"
                if button.GetLabel() != text:
                    button.SetLabel(text)
                    button.SetName(f"{a11y_prefix}, {count} unread")
                    changed = True
                if button.Show(count > 0 and self._msg_list.IsShown()):
                    changed = True
            if changed:
                self._sync_jump_bar_visibility()
                self.Layout()

            # Don't invalidate the focused row for unrelated chat updates.
            last_read = int(chat.get("last_read_outbox_message_id") or 0)
            low, high = sorted((self._read_outbox, last_read))
            self._read_outbox = last_read
            if low != high:
                model = self._msg_list._model
                for idx, message in enumerate(model.messages):
                    mid = int(message.get("id", 0))
                    if message.get("is_outgoing") and low < mid <= high:
                        model._text_cache.pop(mid, None)
                        model.RowChanged(idx)

    def _on_online_count(self, event: ChatOnlineCountChanged) -> None:
        if event.chat_id == self._chat_id:
            self._update_header()

    def _on_chat_action(self, event: ChatActionUpdated) -> None:
        if event.chat_id != self._chat_id:
            return
        previous = self._active_action
        if not event.action_text:
            self._active_action = ""
        else:
            name = self._client.users.get(event.user_id, {}).get("first_name", "")
            self._active_action = f"{name} is {event.action_text}".strip() if name else event.action_text
        self._update_header()
        if (self._preferences and self._preferences.announce_typing and self._active_action
                and previous != self._active_action and self.IsShownOnScreen()
                and self.GetTopLevelParent().IsActive()):
            self._bus.publish_soon(SpeechAnnounceRequested(self._active_action, False))

    def _on_interaction_updated(self, event: MessageInteractionUpdated) -> None:
        if event.chat_id != self._chat_id:
            return
        for m in self._msg_list._model.messages:
            if int(m.get("id", -1)) == event.message_id:
                m["interaction_info"] = event.interaction_info
                self._msg_list._model.refresh_message_id(event.message_id)
                break

    def _append_optimistic_message(
        self, chat_id: int, content: dict[str, Any], *, reply_id: int = 0
    ) -> int:
        self._optimistic_counter += 1
        temp_id = -(100000 + self._optimistic_counter)
        my_id = self._my_user_id()
        msg: dict[str, Any] = {
            "@type": "message",
            "id": temp_id,
            "chat_id": chat_id,
            "is_outgoing": True,
            "_nvgram_optimistic": True,
            "date": int(time.time()),
            "sending_state": {"@type": "messageSendingStatePending"},
            "sender_id": {"@type": "messageSenderUser", "user_id": my_id},
            "content": content,
        }
        if reply_id > 0:
            msg["reply_to"] = {
                "@type": "messageReplyToMessage",
                "chat_id": chat_id,
                "message_id": reply_id,
            }
        self._msg_list.append_message(msg)
        self._msg_list.ensure_visible_row(len(self._msg_list._model.messages) - 1)
        return temp_id

    def _remove_optimistic_message(self, temp_id: int) -> None:
        if not temp_id:
            return
        model = self._msg_list._model
        for idx, m in enumerate(model.messages):
            if m.get("id") == temp_id and m.get("_nvgram_optimistic"):
                del model.messages[idx]
                model._text_cache.pop(temp_id, None)
                model.RowDeleted(idx)
                return

    def _replace_optimistic(self, temp_id: int, message: Any) -> None:
        """Turn the optimistic row into the message TDLib actually created.

        Matched on the temp id the row was made with, never on text: a send
        whose text goes through markdown parsing stores different text from what
        was typed, and comparing the two left the optimistic row behind forever
        as a pending twin of the real message. When the real message is already
        in the list, the optimistic row is dropped instead.
        """
        if not temp_id or not isinstance(message, dict):
            return
        mid = int(message.get("id", 0) or 0)
        # A fast ack can deliver the succeeded (or failed) update before the
        # send's response does. Installing the pending message then left the row
        # saying "Sending..." for good, because the update had already passed.
        final = self._send_replacements.pop(mid, None)
        if final is None:
            final = self._send_replacements.pop(int(temp_id), None)
        if isinstance(final, dict):
            message = final
            mid = int(message.get("id", 0) or 0)
        if not mid:
            self._remove_optimistic_message(temp_id)
            return
        if any(int(m.get("id", 0) or 0) == mid for m in self._msg_list._model.messages):
            self._remove_optimistic_message(temp_id)
            return
        self.replace_outgoing(temp_id, message)

    def _at_newest_end(self) -> bool:
        """Whether the user is sitting at the live end of the chat.

        Decided by where the cursor is. Comparing the window's newest id with
        the chat's last_message id was wrong both ways: last_message lags the
        window, so a live message was inserted into a window the user had
        scrolled back through, and when it lagged the other way a message was
        held back while he was sitting at the bottom of the chat.
        """
        messages = self._msg_list._model.messages
        if not messages:
            return True
        idx = self._msg_list.get_selected_index()
        return idx < 0 or idx >= len(messages) - 1

    def _note_newer_pending(self) -> None:
        """Hold newer messages instead of growing a stale window.

        Entirely invisible: nothing on screen, nothing spoken. The held messages
        arrive when he presses End or scrolls to the bottom, and the count is
        only here so the window knows something is waiting.
        """
        self._pending_newer_count += 1

    def _clear_newer_pending(self) -> None:
        self._pending_newer_count = 0

    def _on_new_message(self, event: NewMessageReceived) -> None:
        if event.chat_id != self._chat_id:
            return
        message = event.message
        if self._message_thread_id > 0:
            msg_tid = int(message.get("message_thread_id", 0) or 0)
            if msg_tid != self._message_thread_id:
                return
        known = self._send_replacements.pop(int(message.get("id", 0) or 0), None)
        if isinstance(known, dict):
            message = known
        if not message.get("is_outgoing") and not self._at_newest_end():
            # Scrolled back: inserting here would shift the window under the
            # user and destroy the row their focus is on. Hold it and say so.
            # Our own messages are never held: the row he just sent belongs in
            # the list whatever the cursor is doing.
            self._note_newer_pending()
            return
        added = self._msg_list.append_message(message)
        if added and message.get("is_outgoing"):
            self._msg_list.ensure_visible_row(len(self._msg_list._model.messages) - 1)
        self._prefetch_missing_replies([message])
        self._start_bot_btn.Hide()
        rm = message.get("reply_markup", {})
        if rm.get("@type") == "replyMarkupShowKeyboard":
            self._update_reply_keyboard(rm)
        elif rm.get("@type") == "replyMarkupRemoveKeyboard":
            self._update_reply_keyboard(None)

    def _on_message_edited(self, event: MessageEdited) -> None:
        if event.chat_id != self._chat_id:
            return
        for m in self._msg_list._model.messages:
            if int(m.get("id", -1)) == event.message_id:
                m["content"] = event.content
                self._msg_list._model.refresh_message_id(event.message_id)
                break
        for m in self._msg_list._model.messages:
            rt = m.get("reply_to")
            if isinstance(rt, dict) and int(rt.get("message_id", 0)) == event.message_id:
                self._msg_list._model.refresh_message_id(int(m.get("id", -1)))

    def _on_message_send_succeeded(self, event: MessageSendSucceeded) -> None:
        """Swap the temporary id TDLib used locally for the real one.

        Without this the row keeps a negative id, so replying to, editing or
        pinning a message you just sent asks Telegram for a message that does
        not exist.
        """
        if event.chat_id != self._chat_id:
            return
        self.replace_outgoing(event.old_message_id, event.message)
        self._bus.publish_soon(SpeechAnnounceRequested("Message sent", False))

    def replace_outgoing(self, old_id, message):
        model = self._msg_list._model
        mid = message.get("id")
        if not mid or not old_id:
            return
        for idx, previous in enumerate(model.messages):
            if previous.get("id") == old_id:
                model.messages[idx] = message
                model._text_cache.pop(old_id, None)
                if old_id in self._selected_ids:
                    self._selected_ids.remove(old_id)
                    self._selected_ids.add(mid)
                model.refresh_message_id(mid)
                return
        # No row carries that id yet: the send's own response has not landed, so
        # remember the final message and install it when the row appears.
        try:
            self._send_replacements[int(old_id)] = message
        except (TypeError, ValueError):
            return

    def _on_message_send_failed(self, event: MessageSendFailed) -> None:
        if event.chat_id != self._chat_id:
            return
        self.replace_outgoing(event.old_message_id, event.message)
        self._run_async(
            self._bus.publish(
                SpeechAnnounceRequested(f"Message not sent. {plain(event.error)}", True)
            )
        )

    def _on_messages_deleted(self, event: MessagesDeleted) -> None:
        if event.chat_id != self._chat_id:
            return
        deleted = set(event.message_ids)
        self._selected_ids.difference_update(deleted)
        self.jump_history = [mid for mid in self.jump_history if mid not in deleted]
        remaining = [m for m in self._msg_list._model.messages if int(m.get("id", -1)) not in deleted]
        if len(remaining) != len(self._msg_list._model.messages):
            self._msg_list.set_messages(remaining, select_last=False)

    def _on_user_status(self, event: UserStatusChanged) -> None:
        if self._chat_id is None:
            return
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        if ctype.get("@type") == "chatTypePrivate" and int(ctype.get("user_id", 0)) == event.user_id:
            self._update_header()

    def _on_playback_state(self, event: PlaybackStateChanged) -> None:
        prev_id = self._msg_list._model.playing_message_id
        new_id = event.message_id if event.state == "playing" else None
        self._msg_list._model.playing_message_id = new_id
        if new_id != prev_id:
            if prev_id is not None:
                self._msg_list._model.refresh_message_id(prev_id)
            if event.message_id != prev_id:
                self._msg_list._model.refresh_message_id(event.message_id)

        if event.natural_end and event.state == "stopped":
            self._auto_advance_playback(event.message_id)

    def _auto_advance_playback(self, finished_msg_id: int) -> None:
        msgs = self._msg_list._model.messages
        start_idx = next(
            (i for i, m in enumerate(msgs) if int(m.get("id", -1)) == finished_msg_id),
            -1,
        )
        if start_idx < 0:
            return
        for idx in range(start_idx + 1, len(msgs)):
            f_obj, _ = self._extract_playable_file(msgs[idx])
            if f_obj is not None:
                self._msg_list.select_row(idx)
                title, artist, dur = self._extract_media_metadata(msgs[idx])
                self._run_async(
                    self._download_and_toggle_play(
                        int(msgs[idx]["id"]),
                        f_obj,
                        title=title,
                        artist=artist,
                        duration_hint=dur,
                    )
                )
                break

    def _on_draft_updated(self, event: ChatDraftUpdated) -> None:
        if event.chat_id != self._chat_id:
            return
        if int(getattr(event, "message_thread_id", 0) or 0) != self._message_thread_id:
            return
        if self._draft_timer and self._draft_timer.IsRunning():
            return
        if self._input_ctrl.GetValue() != event.draft_text:
            self._updating_draft_from_remote = True
            try:
                self._input_ctrl.SetValue(event.draft_text)
                self._input_ctrl.SetInsertionPointEnd()
            finally:
                self._updating_draft_from_remote = False
            self._sync_send_voice_button()

    def _on_input_text(self, _event: wx.CommandEvent) -> None:
        self._sync_send_voice_button()
        val = self._input_ctrl.GetValue()
        prev_val = getattr(self, "_last_input_text", val)
        self._last_input_text = val
        if self._updating_draft_from_remote or self._chat_id is None:
            return
        if self._pending_mentions:
            self._pending_mentions = adjust_mention_spans(prev_val, val, self._pending_mentions)
        caret = self._input_ctrl.GetInsertionPoint()
        self._update_inline_suggestions(val, caret)
        if val.startswith("@") and " " in val:
            bot_part, query = val[1:].split(" ", 1)
            bot_part = bot_part.strip()
            if bot_part:
                if self._inline_timer is not None and self._inline_timer.IsRunning():
                    self._inline_timer.Stop()
                self._inline_seq += 1
                seq = self._inline_seq
                self._inline_timer = wx.CallLater(
                    350, self._trigger_inline_query, bot_part, query, seq
                )

        now = time.monotonic()
        topic_kind = getattr(self, "_topic_kind", "forum")
        if now - self._last_typing_sent >= 4.0 and val:
            self._last_typing_sent = now
            self._run_async(
                self._chat_svc.send_chat_action(
                    self._chat_id,
                    "chatActionTyping",
                    message_thread_id=self._message_thread_id,
                    topic_kind=topic_kind,
                )
            )
        if self._draft_timer is not None and self._draft_timer.IsRunning():
            self._draft_timer.Stop()
        cid = self._chat_id
        tid = self._message_thread_id
        reply_id = self._reply_to_id
        self._draft_timer = wx.CallLater(
            1000,
            lambda: self._run_async(
                self._chat_svc.set_chat_draft(
                    cid, val, reply_id, message_thread_id=tid, topic_kind=topic_kind
                )
            ),
        )

    def _update_inline_suggestions(self, val: str, caret: int) -> None:
        if self._chat_id is None:
            self._hide_suggestions()
            return
        mention_tok = extract_mention_token(val, caret)
        if mention_tok is not None:
            start, end, query = mention_tok
            self._suggestion_span = (start, end)
            self._suggestion_mode = "mention"
            local_items = self._seed_local_mention_candidates(self._chat_id, query)
            if local_items:
                self._show_suggestions("mention", local_items)
            elif self._suggestions_list.IsShown():
                self._hide_suggestions(keep_mode=True)
            if self._mention_timer is not None and self._mention_timer.IsRunning():
                self._mention_timer.Stop()
            self._mention_seq += 1
            seq = self._mention_seq
            cid = self._chat_id
            self._mention_timer = wx.CallLater(
                120, self._trigger_mention_lookup, cid, query, seq
            )
            return

        cmd_tok = extract_command_token(val, caret)
        if cmd_tok is not None and self._bot_commands:
            start, end, query = cmd_tok
            q = query.lower()
            items = []
            for cmd, desc in self._bot_commands:
                if q and not cmd.lower().startswith(q) and q not in desc.lower():
                    continue
                label = f"/{cmd} — {desc}" if desc else f"/{cmd}"
                items.append(
                    {
                        "kind": "cmd",
                        "name": f"/{cmd}",
                        "username": "",
                        "label": label,
                        "insert_text": f"/{cmd} ",
                        "needs_entity": False,
                    }
                )
            self._suggestion_span = (start, end)
            if items:
                self._show_suggestions("cmd", items)
            else:
                self._hide_suggestions()
            return

        if self._mention_timer is not None and self._mention_timer.IsRunning():
            self._mention_timer.Stop()
        self._mention_seq += 1
        self._hide_suggestions()

    def _seed_local_mention_candidates(self, chat_id: int, query: str) -> list[dict[str, Any]]:
        """Return immediate cached/loaded member candidates matching *query*."""
        q = query.strip().lower()
        my_id = int(getattr(self._client, "my_user_id", 0) or 0)
        users = getattr(self._client, "users", {}) or {}
        builder = getattr(ChatService, "build_mention_candidate", None)
        merged: list[dict[str, Any]] = []
        seen: set[int] = set()

        for cand in self._member_cache.get(chat_id, ()):
            uid = int(cand.get("user_id", 0))
            if uid and uid not in seen and uid != my_id:
                seen.add(uid)
                merged.append(cand)

        if builder is not None:
            for msg in reversed(self._msg_list._model.messages[-120:]):
                sender = msg.get("sender_id") or {}
                if sender.get("@type") != "messageSenderUser":
                    continue
                uid = int(sender.get("user_id", 0))
                if not uid or uid == my_id or uid in seen:
                    continue
                user = users.get(uid)
                if not user:
                    continue
                cand = builder(user, uid)
                if cand is not None:
                    seen.add(uid)
                    merged.append(cand)

        if not q:
            return merged[:25]
        return [
            c
            for c in merged
            if q in str(c.get("name", "")).lower() or q in str(c.get("username", "")).lower()
        ][:25]

    def _trigger_mention_lookup(self, chat_id: int, query: str, seq: int) -> None:
        if not self or chat_id != self._chat_id or seq != self._mention_seq:
            return
        search_fn = getattr(self._chat_svc, "search_mention_candidates", None)
        if not callable(search_fn):
            return
        self._run_async(self._fetch_mention_candidates(chat_id, query, seq, search_fn))

    async def _fetch_mention_candidates(
        self, chat_id: int, query: str, seq: int, search_fn: Callable[..., Any]
    ) -> None:
        try:
            items = await search_fn(
                chat_id, query, topic_id=self._message_thread_id, limit=25
            )
            wx.CallAfter(self._apply_mention_candidates, chat_id, query, seq, list(items or ()))
        except Exception:
            pass

    def _apply_mention_candidates(
        self, chat_id: int, query: str, seq: int, items: list[dict[str, Any]]
    ) -> None:
        if not self or chat_id != self._chat_id or seq != self._mention_seq:
            return
        if not query:
            self._member_cache[chat_id] = items
        elif items:
            existing = {int(c.get("user_id", 0)): c for c in self._member_cache.get(chat_id, ())}
            for cand in items:
                uid = int(cand.get("user_id", 0))
                if uid:
                    existing[uid] = cand
            self._member_cache[chat_id] = list(existing.values())

        val = self._input_ctrl.GetValue()
        caret = self._input_ctrl.GetInsertionPoint()
        tok = extract_mention_token(val, caret)
        if tok is None:
            self._hide_suggestions()
            return
        self._suggestion_span = (tok[0], tok[1])
        combined = list(items)
        seen = {int(c.get("user_id", 0)) for c in combined}
        for local in self._seed_local_mention_candidates(chat_id, tok[2]):
            uid = int(local.get("user_id", 0))
            if uid not in seen:
                seen.add(uid)
                combined.append(local)
        if combined:
            self._show_suggestions("mention", combined[:25])
        else:
            self._hide_suggestions()

    def _show_suggestions(self, mode: str, items: list[dict[str, Any]]) -> None:
        if not items:
            self._hide_suggestions()
            return
        prev_selected_label = ""
        cur_sel = self._suggestions_list.GetSelection()
        if 0 <= cur_sel < len(self._suggestion_items):
            prev_selected_label = str(self._suggestion_items[cur_sel].get("label", ""))

        self._suggestion_mode = mode
        self._suggestion_items = list(items)
        labels = [str(it.get("label", "")) for it in self._suggestion_items]
        a11y_name = "Mention suggestions" if mode == "mention" else "Command suggestions"
        self._suggestions_list.SetName(a11y_name)
        was_shown = self._suggestions_list.IsShown()
        self._suggestions_list.Set(labels)
        if prev_selected_label and prev_selected_label in labels:
            self._suggestions_list.SetSelection(labels.index(prev_selected_label))
        else:
            self._suggestions_list.SetSelection(wx.NOT_FOUND)
        if not was_shown:
            self._suggestions_list.Show()
            self.Layout()

        announce_key = (mode, len(labels), labels[0])
        if announce_key != self._last_suggestion_announce_key:
            self._last_suggestion_announce_key = announce_key
            noun = {"mention": "mention", "inline": "inline"}.get(mode, "command")
            plural = "" if len(labels) == 1 else "s"
            self._bus.publish_soon(
                SpeechAnnounceRequested(
                    f"{len(labels)} {noun} suggestion{plural}. Down arrow to choose.",
                    False,
                )
            )

    def _hide_suggestions(self, *, keep_mode: bool = False) -> None:
        if not keep_mode:
            self._suggestion_mode = ""
        self._suggestion_items = []
        self._last_suggestion_announce_key = None
        self._suggestions_list.SetSelection(wx.NOT_FOUND)
        if self._suggestions_list.IsShown():
            self._suggestions_list.Hide()
            self.Layout()

    def _move_suggestion_selection(self, delta: int) -> None:
        count = len(self._suggestion_items)
        if count <= 0:
            return
        cur = self._suggestions_list.GetSelection()
        if cur == wx.NOT_FOUND:
            nxt = 0 if delta > 0 else count - 1
        else:
            nxt = max(0, min(count - 1, cur + delta))
        self._suggestions_list.SetSelection(nxt)
        self._suggestions_list.EnsureVisible(nxt)
        label = str(self._suggestion_items[nxt].get("label", ""))
        self._bus.publish_soon(
            SpeechAnnounceRequested(f"{label}, {nxt + 1} of {count}", True)
        )

    def _accept_suggestion(self, index: int | None = None) -> bool:
        if not self._suggestion_items:
            return False
        idx = self._suggestions_list.GetSelection() if index is None else index
        if not (0 <= idx < len(self._suggestion_items)):
            return False
        item = self._suggestion_items[idx]
        if item.get("kind") == "inline":
            qid = int(item.get("query_id", 0))
            rid = str(item.get("result_id", ""))
            self._hide_suggestions()
            self._send_inline_choice(qid, rid)
            return
        insert_text = str(item.get("insert_text", ""))
        if not insert_text:
            return False
        val = self._input_ctrl.GetValue()
        start, end = self._suggestion_span
        start = max(0, min(start, len(val)))
        end = max(start, min(end, len(val)))
        new_val = val[:start] + insert_text + val[end:]
        new_caret = start + len(insert_text)
        if item.get("needs_entity") and item.get("user_id") and item.get("name"):
            nm = str(item["name"])
            self._pending_mentions.append((int(item["user_id"]), nm, start, start + len(nm)))
        if item.get("kind") == "command" and insert_text.startswith("/"):
            self._accepted_command_prefix = insert_text.strip()
        if self._mention_timer is not None and self._mention_timer.IsRunning():
            self._mention_timer.Stop()
        self._mention_seq += 1
        self._hide_suggestions()
        self._updating_draft_from_remote = True
        try:
            self._input_ctrl.SetValue(new_val)
            self._input_ctrl.SetInsertionPoint(new_caret)
        finally:
            self._updating_draft_from_remote = False
        self._sync_send_voice_button()
        self._input_ctrl.SetFocus()
        spoken = f"@{item['username']}" if item.get("username") else str(item.get("name", "")).strip()
        self._bus.publish_soon(SpeechAnnounceRequested(f"Inserted {spoken}", True))
        return True

    def _on_suggestions_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) or (
            code == wx.WXK_TAB and not event.ShiftDown() and not event.ControlDown()
        ):
            if self._accept_suggestion():
                return
        if code == wx.WXK_TAB and event.ShiftDown():
            self._input_ctrl.SetFocus()
            return
        if code == wx.WXK_ESCAPE:
            self._hide_suggestions()
            self._input_ctrl.SetFocus()
            return
        event.Skip()

    def _show_command_menu(self) -> None:
        if not self._bot_commands or self._input_ctrl.GetValue() != "/":
            return
        self._update_inline_suggestions("/", 1)

    def _insert_bot_command(self, cmd: str) -> None:
        self._updating_draft_from_remote = True
        try:
            self._input_ctrl.SetValue(f"/{cmd} ")
            self._input_ctrl.SetInsertionPointEnd()
        finally:
            self._updating_draft_from_remote = False
        self._sync_send_voice_button()
        self._input_ctrl.SetFocus()

    def _on_input_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if self._suggestions_list.IsShown() and self._suggestion_items:
            if code == wx.WXK_DOWN:
                self._move_suggestion_selection(1)
                return
            if code == wx.WXK_UP:
                self._move_suggestion_selection(-1)
                return
            if code == wx.WXK_ESCAPE:
                self._hide_suggestions()
                return
            if (
                code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
                and not event.ShiftDown()
                and self._suggestions_list.GetSelection() != wx.NOT_FOUND
            ):
                self._accept_suggestion()
                return
            if (
                code == wx.WXK_TAB
                and not event.ShiftDown()
                and not event.ControlDown()
                and self._suggestions_list.GetSelection() != wx.NOT_FOUND
            ):
                self._accept_suggestion()
                return
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            ctrl_required = bool(self._preferences and self._preferences.ctrl_enter)
            if event.ShiftDown() or (ctrl_required and not event.ControlDown()):
                self._input_ctrl.WriteText("\n")
            else:
                self._on_send(event)
            return
        if code == wx.WXK_TAB and event.ShiftDown() and not event.ControlDown():
            if self._suggestions_list.IsShown():
                self._suggestions_list.SetFocus()
                return
            if self._reply_kb_panel.IsShown():
                kb_children = self._focusable(self._reply_kb_ctrls)
                if kb_children:
                    kb_children[-1].SetFocus()
                    return
            if self._msg_actions_panel.IsShown():
                act_children = self._action_focus_children()
                if act_children:
                    act_children[-1].SetFocus()
                    return
            self._msg_list.SetFocus()
            return
        if code == wx.WXK_ESCAPE and self._audio_svc.is_recording:
            self._cancel_voice_recording()
            return
        if code == wx.WXK_ESCAPE and self._reply_to_id > 0:
            self._cancel_reply()
            return
        if event.GetModifiers() == wx.MOD_CONTROL and code == ord("R"):
            self._on_toggle_voice_record(event)
            return
        if event.ControlDown() and code == ord("O"):
            self._pick_and_send_files()
            return
        if event.GetModifiers() == wx.MOD_CONTROL and code == ord("V"):
            if self._handle_clipboard_paste():
                return
        if event.GetModifiers() == wx.MOD_CONTROL and code == ord("B"):
            self._wrap_input_selection("**", "**")
            return
        if event.GetModifiers() == wx.MOD_CONTROL and code == ord("I"):
            self._wrap_input_selection("__", "__")
            return
        if event.ControlDown() and event.ShiftDown() and code == ord("M"):
            self._wrap_input_selection("`", "`")
            return
        if event.ControlDown() and event.ShiftDown() and code == ord("S"):
            self._wrap_input_selection("||", "||")
            return
        if event.ControlDown() and not event.ShiftDown() and code == ord("K"):
            self._insert_markdown_link()
            return
        event.Skip()

    def _wrap_input_selection(self, prefix: str, suffix: str) -> None:
        start, end = self._input_ctrl.GetSelection()
        val = self._input_ctrl.GetValue()
        selected = val[start:end]
        new_val = val[:start] + prefix + selected + suffix + val[end:]
        self._input_ctrl.SetValue(new_val)
        if selected:
            self._input_ctrl.SetInsertionPoint(end + len(prefix) + len(suffix))
        else:
            self._input_ctrl.SetInsertionPoint(start + len(prefix))

    def _insert_markdown_link(self) -> None:
        start, end = self._input_ctrl.GetSelection()
        val = self._input_ctrl.GetValue()
        selected = val[start:end] or "link"
        url = wx.GetTextFromUser("Enter URL:", "Insert Link", "https://", self)
        if not url.strip():
            return
        snippet = f"[{selected}]({url.strip()})"
        self._input_ctrl.SetValue(val[:start] + snippet + val[end:])
        self._input_ctrl.SetInsertionPoint(start + len(snippet))

    @staticmethod
    def _read_clipboard_bytes(mime: str) -> bytes | None:
        fmt = wx.DataFormat(mime)
        if not wx.TheClipboard.IsSupported(fmt):
            return None
        obj = wx.CustomDataObject(fmt)
        if not wx.TheClipboard.GetData(obj):
            return None
        raw = obj.GetData()
        if not raw:
            return None
        data = bytes(raw)
        return data if data else None

    @staticmethod
    def _write_temp_file(data: bytes, suffix: str) -> str:
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        try:
            tmp.write(data)
        finally:
            tmp.close()
        return tmp.name

    @staticmethod
    def _retrieve_portal_file_transfer(key: str) -> list[str]:
        """Resolve an xdg-desktop-portal FileTransfer key via gdbus (no gi/GTK GType conflicts)."""
        cleaned = key.replace("\x00", "").strip()
        if not cleaned or cleaned.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._:/-]+", cleaned):
            return []
        try:
            proc = subprocess.run(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.freedesktop.portal.Documents",
                    "--object-path",
                    "/org/freedesktop/portal/documents",
                    "--method",
                    "org.freedesktop.portal.FileTransfer.RetrieveFiles",
                    cleaned,
                    "{}",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode != 0:
                logger.debug("gdbus RetrieveFiles failed: %s", proc.stderr.strip())
                return []
            # gdbus prints e.g.: (['/run/user/1000/doc/abc123/file.png'],)
            paths = re.findall(r"'((?:\\'|[^'])*)'", proc.stdout)
            resolved = [p.replace("\\'", "'") for p in paths]
            return [p for p in resolved if Path(p).is_file()]
        except Exception as err:
            logger.debug("FileTransfer portal RetrieveFiles failed: %s", err)
            return []

    async def _resolve_and_confirm_portal_files(self, key: str) -> None:
        paths = await asyncio.to_thread(self._retrieve_portal_file_transfer, key)
        if paths:
            wx.CallAfter(
                self._confirm_and_send_files,
                paths,
                f"Send {len(paths)} Pasted File(s)",
                False,
            )
        else:
            await self._bus.publish(
                SpeechAnnounceRequested(
                    "Cannot access the copied file from clipboard. Try Attach instead.",
                    True,
                )
            )

    def _extract_clipboard_attachment(self) -> tuple[list[str], str, bool] | None:
        """Return (paths, dialog_title, is_temp) for clipboard files, SVG, or images."""
        saw_file_uris = False

        # 0. XDG Desktop Portal FileTransfer (zero-permission Flatpak copy-paste)
        raw_portal_key = self._read_clipboard_bytes("application/vnd.portal.filetransfer")
        if raw_portal_key:
            key_text = raw_portal_key.decode("utf-8", errors="ignore").replace("\x00", "").strip()
            if key_text:
                return [], f"PORTAL_TRANSFER:{key_text}", False

        # 1. Native file list (Windows/macOS and some Linux apps)
        if wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_FILENAME)):
            file_obj = wx.FileDataObject()
            if wx.TheClipboard.GetData(file_obj):
                paths = [p for p in file_obj.GetFilenames() if Path(p).is_file()]
                if paths:
                    return paths, f"Send {len(paths)} Pasted File(s)", False
                if file_obj.GetFilenames():
                    saw_file_uris = True

        # 2. Linux/GTK file managers (Nautilus, Dolphin, Thunar, PCManFM, etc.)
        for mime in ("x-special/gnome-copied-files", "text/uri-list"):
            raw = self._read_clipboard_bytes(mime)
            if raw:
                paths = parse_clipboard_uri_list(raw)
                if paths:
                    return paths, f"Send {len(paths)} Pasted File(s)", False
                if extract_clipboard_raw_paths(raw):
                    saw_file_uris = True

        # 3. Vector SVG image clipboard format (keep lossless .svg)
        svg_bytes = self._read_clipboard_bytes("image/svg+xml")
        if svg_bytes:
            cleaned = svg_bytes.rstrip(b"\x00")
            if cleaned:
                return [self._write_temp_file(cleaned, ".svg")], "Send Pasted SVG", True

        # 4. Raw image MIME formats (screenshots, browsers, editors)
        for mime, suffix in _CLIPBOARD_IMAGE_FORMATS:
            img_bytes = self._read_clipboard_bytes(mime)
            if img_bytes:
                return [self._write_temp_file(img_bytes, suffix)], "Send Pasted Image", True

        # 5. Bitmap fallback (screenshots / apps exposing only DF_BITMAP)
        if wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_BITMAP)):
            bmp_obj = wx.BitmapDataObject()
            if wx.TheClipboard.GetData(bmp_obj):
                bmp = bmp_obj.GetBitmap()
                if bmp.IsOk():
                    img = bmp.ConvertToImage()
                    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
                    tmp.close()
                    if img.SaveFile(tmp.name, wx.BITMAP_TYPE_PNG):
                        return [tmp.name], "Send Pasted Image", True
                    try:
                        Path(tmp.name).unlink(missing_ok=True)
                    except OSError:
                        pass

        # 6. Plain-text standalone SVG markup OR plain-text local file paths / file:// URIs
        if wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_UNICODETEXT)) or wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_TEXT)):
            text_obj = wx.TextDataObject()
            if wx.TheClipboard.GetData(text_obj):
                text = text_obj.GetText()
                if is_clipboard_svg_markup(text):
                    svg_data = text.replace("\x00", "").strip().encode("utf-8")
                    return [self._write_temp_file(svg_data, ".svg")], "Send Pasted SVG", True
                text_paths = parse_clipboard_plain_text_files(text)
                if text_paths:
                    return text_paths, f"Send {len(text_paths)} Pasted File(s)", False

        if saw_file_uris:
            return [], "INACCESSIBLE_FILES", False
        return None

    def _handle_clipboard_paste(self) -> bool:
        if self._chat_id is None or not wx.TheClipboard.Open():
            return False
        try:
            extracted = self._extract_clipboard_attachment()
        except Exception as err:
            logger.warning("Clipboard paste failed: %s", err)
            return False
        finally:
            wx.TheClipboard.Close()
        if extracted is None:
            return False
        paths, title, is_temp = extracted
        if title.startswith("PORTAL_TRANSFER:"):
            key = title.split(":", 1)[1]
            self._run_async(self._resolve_and_confirm_portal_files(key))
            return True
        if title == "INACCESSIBLE_FILES":
            self._bus.publish_soon(
                SpeechAnnounceRequested(
                    "Cannot access the copied file from clipboard. Try Attach instead.",
                    True,
                )
            )
            return True
        wx.CallAfter(self._confirm_and_send_files, paths, title, is_temp)
        return True

    def _prompt_attachment_caption(self, paths: list[str], title: str) -> str | None:
        """Show an accessible caption dialog with Send / Cancel buttons. Returns None on cancel."""
        if len(paths) == 1:
            prompt = f"Optional caption for {Path(paths[0]).name}:"
        else:
            prompt = f"Optional caption for {len(paths)} files:"
        dlg = wx.Dialog(self, title=title, size=(420, -1))
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(wx.StaticText(dlg, label=prompt), 0, wx.ALL | wx.EXPAND, 12)
        caption_ctrl = wx.TextCtrl(dlg, style=wx.TE_PROCESS_ENTER, name="Caption")
        caption_ctrl.SetHint("Optional caption...")
        root.Add(caption_ctrl, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)

        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        send_btn = wx.Button(dlg, wx.ID_OK, label="Send")
        send_btn.SetDefault()
        cancel_btn = wx.Button(dlg, wx.ID_CANCEL, label="Cancel")
        btn_sizer.AddStretchSpacer(1)
        btn_sizer.Add(cancel_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(send_btn, 0)
        root.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 12)

        dlg.SetSizerAndFit(root)
        dlg.CentreOnParent()
        caption_ctrl.Bind(wx.EVT_TEXT_ENTER, lambda _e: dlg.EndModal(wx.ID_OK))
        caption_ctrl.SetFocus()

        try:
            if dlg.ShowModal() == wx.ID_OK:
                return caption_ctrl.GetValue()
            return None
        finally:
            dlg.Destroy()

    def _confirm_and_send_files(
        self, paths: list[str], title: str, is_temp: bool = False
    ) -> None:
        caption = self._prompt_attachment_caption(paths, title)
        if caption is not None:
            self._send_files(paths, caption)
        elif is_temp:
            for p in paths:
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError:
                    pass

    def _trigger_inline_query(self, bot_username: str, query: str, seq: int) -> None:
        if self._chat_id is None:
            return
        self._run_async(self._fetch_inline_results(self._chat_id, bot_username, query, seq))

    async def _fetch_inline_results(
        self, chat_id: int, bot_username: str, query: str, seq: int
    ) -> None:
        try:
            chats = await self._chat_svc.search_public_chats(bot_username)
            bot_uid = 0
            for c in chats:
                ctype = c.get("type", {})
                if ctype.get("@type") == "chatTypePrivate":
                    uid = int(ctype.get("user_id", 0))
                    u = self._client.users.get(uid, {})
                    if u.get("type", {}).get("@type") == "userTypeBot":
                        bot_uid = uid
                        break
            if not bot_uid:
                return
            res = await self._msg_svc.get_inline_bot_results(bot_uid, chat_id, query)
            qid = int(res.get("inline_query_id", 0))
            items = list(res.get("results", ()))
            wx.CallAfter(self._apply_inline_results, seq, qid, items)
        except Exception:
            pass

    def _apply_inline_results(self, seq: int, qid: int, items: list[dict[str, Any]]) -> None:
        if not self or self.IsBeingDeleted() or seq != self._inline_seq or not items or self._chat_id is None:
            return
        suggestions: list[dict[str, Any]] = []
        for r in items[:20]:
            title = r.get("title") or r.get("type") or r.get("@type", "Result")
            desc = r.get("description", "")
            label = f"{title} — {desc}" if desc else str(title)
            rid = str(r.get("id", ""))
            if rid:
                suggestions.append(
                    {
                        "kind": "inline",
                        "query_id": qid,
                        "result_id": rid,
                        "name": str(title),
                        "label": label,
                        "insert_text": "",
                        "needs_entity": False,
                    }
                )
        if suggestions:
            self._show_suggestions("inline", suggestions)

    def _send_inline_choice(self, query_id: int, result_id: str) -> None:
        if self._chat_id is None or not result_id:
            return
        cid = self._chat_id
        tid = self._message_thread_id
        reply_id = self._reply_to_id
        saved_text = self._input_ctrl.GetValue()
        self._cancel_reply()
        self._input_ctrl.Clear()
        self._last_input_text = ""
        self._sync_send_voice_button()
        future = self._run_async(
            self._msg_svc.send_inline_result(
                cid,
                query_id,
                result_id,
                reply_to_message_id=reply_id,
                message_thread_id=tid,
                topic_kind=getattr(self, "_topic_kind", "forum"),
            )
        )
        if future is not None and hasattr(future, "add_done_callback"):
            future.add_done_callback(
                lambda f: wx.CallAfter(self._on_inline_send_done, f, cid, tid, saved_text)
            )

    def _on_inline_send_done(self, future: Any, cid: int, tid: int, saved_text: str) -> None:
        if not self or self.IsBeingDeleted() or future.cancelled():
            return
        exc = future.exception()
        if exc is not None:
            if cid == self._chat_id and tid == self._message_thread_id and not self._input_ctrl.GetValue():
                self._input_ctrl.SetValue(saved_text)
                self._input_ctrl.SetInsertionPointEnd()
                self._sync_send_voice_button()
            self._show_send_error(exc)

    def _reply_keyboard_items(self, markup: dict[str, Any] | None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not markup or markup.get("@type") != "replyMarkupShowKeyboard":
            return items
        for row in markup.get("rows", ())[:3]:
            for btn in row[:4]:
                lbl = str(btn.get("text", "Button"))
                items.append({"kind": "quick_text", "label": lbl, "value": lbl})
        return items

    def _create_quick_text_control(self, index: int, item: dict[str, Any]) -> wx.Window:
        ctrl = wx.Button(self._reply_kb_panel, label=item["label"])
        ctrl.SetName(item["label"])
        ctrl.Bind(wx.EVT_BUTTON, lambda _e, i=index: self._send_quick_text_at(i))
        return ctrl

    def _send_quick_text_at(self, index: int) -> None:
        if 0 <= index < len(self._reply_kb_items):
            self._send_quick_text(str(self._reply_kb_items[index].get("value", "")))

    def _update_reply_keyboard(self, markup: dict[str, Any] | None) -> None:
        """Show the bot's reply keyboard, relabelling buttons in place.

        Every new message in a bot chat carries the markup, so rebuilding the
        bar each time destroyed whichever button the user was standing on.
        """
        items = self._reply_keyboard_items(markup)
        if items == self._reply_kb_items and self._reply_kb_panel.IsShown() == bool(items):
            return
        if self._reply_kb_panel.IsShown():
            focused_index = self._focused_index(self._reply_kb_ctrls)
            old_items = list(self._reply_kb_items)
        else:
            focused_index = None
            old_items = []
            self._reply_kb_sizer.Clear(delete_windows=True)
            self._reply_kb_ctrls = []
            self._reply_kb_items = []
        plan = plan_action_panel(old_items, items, focused_index, keep_slot=True)
        self._reply_kb_ctrls = self._apply_bar_plan(
            plan,
            self._reply_kb_panel,
            self._reply_kb_sizer,
            self._reply_kb_ctrls,
            self._create_quick_text_control,
            flags=wx.RIGHT,
            border=6,
        )
        self._reply_kb_items = [dict(slot.item) for slot in plan.slots]

    def _send_quick_text(self, text: str) -> None:
        if self._chat_id is not None and text:
            self._run_async(
                self._send_text_async(self._chat_id, text, 0, "", self._message_thread_id)
            )

    def _on_start_bot(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is not None and self._bot_user_id:
            self._run_async(self._msg_svc.send_bot_start(self._bot_user_id, self._chat_id))
            self._start_bot_btn.Hide()
            self.Layout()

    def _on_join_chat(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is not None:
            self._run_async(self._join_and_onboard(self._chat_id))

    async def _join_and_onboard(self, chat_id: int) -> None:
        try:
            await self._chat_svc.join_chat(chat_id)
            chat = self._client.chats.get(chat_id, {})
            ctype = chat.get("type", {})
            if ctype.get("@type") == "chatTypeSupergroup":
                sg_id = int(ctype.get("supergroup_id", 0))
                if sg_id:
                    sg = await self._chat_svc.get_supergroup(sg_id)
                    if sg:
                        self._client.supergroups[sg_id] = sg
            title = str(chat.get("title", "chat"))
            await self._bus.publish(SpeechAnnounceRequested(f"Joined {title}", True))
            wx.CallAfter(self._finish_join_onboarding, chat_id)
            await self._load_chat(chat_id)
            await self._load_bot_commands(chat_id)
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Could not join. {plain(err)}", True))

    def _finish_join_onboarding(self, chat_id: int) -> None:
        if self._chat_id != chat_id:
            return
        self._update_header()
        if self._input_ctrl.IsShown():
            self._input_ctrl.SetFocus()

    def _on_open_topics(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        title = self._client.chats.get(self._chat_id, {}).get("title", "Forum")
        dlg = TopicsDialog(
            self,
            self._chat_id,
            title,
            self._chat_svc,
            self._run_async,
            lambda cid, tid: self.open_chat(cid, message_thread_id=tid),
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_open_pinned(self, _event: wx.Event) -> None:
        if self._chat_id is None:
            return
        dlg = PinnedMessagesDialog(
            self,
            self._chat_id,
            self._chat_svc,
            self._run_async,
            on_jump=self._jump_to_message_id,
            client=self._client,
        )
        dlg.ShowModal()
        dlg.Destroy()
        self._run_async(self._refresh_pinned_bar(self._chat_id))

    def _on_manage_group(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = GroupManageDialog(
            self,
            self._chat_id,
            self._client,
            self._chat_svc,
            self._run_async,
            on_left_chat=self._on_back,
            on_updated=self._update_header,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _open_comments_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        self._comments_seq = getattr(self, "_comments_seq", 0) + 1
        seq = self._comments_seq
        self._run_async(self._load_comments_thread(self._chat_id, int(msg["id"]), seq))

    async def _load_comments_thread(self, chat_id: int, message_id: int, seq: int = 0) -> None:
        try:
            thread = await self._msg_svc.get_message_thread(chat_id, message_id)
            if seq and seq != getattr(self, "_comments_seq", 0):
                return
            if chat_id != self._chat_id:
                return
            target_cid = int(thread.get("chat_id", 0))
            thread_id = int(thread.get("message_thread_id", 0))
            if target_cid:
                wx.CallAfter(
                    self.open_chat,
                    target_cid,
                    message_thread_id=thread_id,
                    topic_kind="thread",
                )
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Comments unavailable. {plain(err)}", True))

    def _my_user_id(self) -> int:
        opts = getattr(self._client, "options", None) or {}
        try:
            return int(getattr(self._client, "my_user_id", 0) or opts.get("my_id") or 0)
        except (TypeError, ValueError):
            return 0

    def _is_saved_messages(self) -> bool:
        if self._chat_id is None:
            return False
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        if ctype.get("@type") != "chatTypePrivate":
            return False
        my_id = self._my_user_id()
        return my_id > 0 and int(ctype.get("user_id", 0) or 0) == my_id

    def _get_sender_name(self, msg: dict[str, Any]) -> str:
        sender = msg.get("sender_id", {})
        if sender.get("@type") == "messageSenderUser":
            uid = int(sender["user_id"])
            user = self._client.users.get(uid)
            if user and user.get("first_name"):
                return str(user["first_name"])
            if msg.get("is_outgoing") and uid in (0, self._my_user_id()):
                return "You"
            return f"User {uid}"
        if sender.get("@type") == "messageSenderChat":
            cid = int(sender["chat_id"])
            return self._client.chats.get(cid, {}).get("title", f"Chat {cid}")
        return "Unknown"

    def _get_message_preview_text(self, msg: dict[str, Any], max_len: int = 35) -> str:
        return format_message_preview(msg, max_len=max_len) or "Message"

    def _resolve_reply_info(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        reply_to = msg.get("reply_to")
        if not isinstance(reply_to, dict):
            return None
        target_id = int(reply_to.get("message_id", 0))
        reply_chat_id = int(reply_to.get("chat_id", 0)) or (self._chat_id or 0)
        quote_text = " ".join(str(reply_to.get("quote", {}).get("text", {}).get("text", "")).split())
        if len(quote_text) > 35:
            quote_text = f"{quote_text[:32].rstrip()}..."

        target_msg: dict[str, Any] | None = None
        if target_id > 0:
            if reply_chat_id == (self._chat_id or 0):
                for m in self._msg_list._model.messages:
                    if int(m.get("id", -1)) == target_id:
                        target_msg = m
                        break
            if target_msg is None:
                target_msg = self._reply_cache.get((reply_chat_id, target_id))

        if target_msg is not None:
            sender = self._get_sender_name(target_msg)
            snippet = quote_text or self._get_message_preview_text(target_msg)
            return {
                "message_id": target_id,
                "chat_id": reply_chat_id,
                "sender": sender,
                "snippet": snippet,
            }

        origin = reply_to.get("origin", {})
        origin_sender = ""
        if isinstance(origin, dict):
            otype = origin.get("@type", "")
            if otype == "messageOriginUser":
                uid = int(origin.get("sender_user_id", 0))
                if uid:
                    origin_sender = self._client.users.get(uid, {}).get("first_name", f"User {uid}")
            elif otype == "messageOriginChat":
                cid = int(origin.get("sender_chat_id", 0))
                if cid:
                    origin_sender = self._client.chats.get(cid, {}).get("title", f"Chat {cid}")
            elif otype == "messageOriginChannel":
                cid = int(origin.get("chat_id", 0))
                if cid:
                    origin_sender = self._client.chats.get(cid, {}).get("title", f"Chat {cid}")
            elif otype == "messageOriginHiddenUser":
                origin_sender = str(origin.get("sender_name", ""))

        if origin_sender or quote_text:
            return {
                "message_id": target_id,
                "chat_id": reply_chat_id,
                "sender": origin_sender,
                "snippet": quote_text,
            }
        return None

    def _prefetch_missing_replies(self, messages: list[dict[str, Any]]) -> None:
        if self._chat_id is None:
            return
        loaded_ids = {int(m.get("id", -1)) for m in self._msg_list._model.messages}
        targets: list[tuple[int, int]] = []
        for m in messages:
            rt = m.get("reply_to")
            if not isinstance(rt, dict):
                continue
            tid = int(rt.get("message_id", 0))
            rcid = int(rt.get("chat_id", 0)) or self._chat_id
            if tid <= 0 or rcid == 0:
                continue
            if rcid == self._chat_id and tid in loaded_ids:
                continue
            key = (rcid, tid)
            if key in self._reply_cache or key in self._pending_reply_fetches:
                continue
            self._pending_reply_fetches.add(key)
            targets.append(key)
        if targets:
            self._run_async(self._fetch_reply_targets(self._chat_id, targets))

    async def _fetch_reply_targets(
        self, expected_chat_id: int, targets: list[tuple[int, int]]
    ) -> None:
        fetched: dict[tuple[int, int], dict[str, Any] | None] = {}
        for rcid, tid in targets:
            try:
                fetched[(rcid, tid)] = await self._msg_svc.get_message(rcid, tid)
            except Exception:
                fetched[(rcid, tid)] = None
        wx.CallAfter(self._apply_fetched_replies, expected_chat_id, fetched)

    def _apply_fetched_replies(
        self, expected_chat_id: int, fetched: dict[tuple[int, int], dict[str, Any] | None]
    ) -> None:
        if expected_chat_id != self._chat_id:
            return
        target_ids: set[int] = set()
        for key, val in fetched.items():
            self._pending_reply_fetches.discard(key)
            self._reply_cache[key] = val
            if val is not None:
                target_ids.add(key[1])
        if not target_ids:
            return
        selected_raw = self._msg_list.get_selected_raw_message()
        selected_id = int(selected_raw.get("id", -1)) if selected_raw else -1
        refresh_selected = False
        for m in self._msg_list._model.messages:
            rt = m.get("reply_to")
            if isinstance(rt, dict) and int(rt.get("message_id", 0)) in target_ids:
                mid = int(m.get("id", -1))
                self._msg_list._model.refresh_message_id(mid)
                if mid == selected_id:
                    refresh_selected = True
        if refresh_selected:
            self._on_message_selected(self._msg_list.get_selected_raw_message())

    def _format_message(self, msg: dict[str, Any]) -> str:
        if msg.get("@type") == "unread_separator":
            cnt = int(msg.get("unread_count", 0))
            if cnt == 1:
                return "Separator: 1 Unread Message"
            if cnt > 1:
                return f"Separator: {cnt} Unread Messages"
            return "Separator: Unread Messages"
        sender_name = self._get_sender_name(msg)

        body = format_message_body(msg, client=self._client)

        extras: list[str] = []
        # Reactions
        reactions = (
            msg.get("interaction_info", {}).get("reactions", {}).get("reactions", ())
        )
        if reactions:
            r_parts = []
            for r in reactions:
                rtype = r.get("type", {})
                if rtype.get("@type") == "reactionTypeEmoji":
                    r_parts.append(f"{rtype.get('emoji', '')} {r.get('total_count', 1)}")
            if r_parts:
                extras.append(f"Reactions: {', '.join(r_parts)}")

        # Download progress (live MB / % when active)
        f_obj, _ = self._extract_downloadable_file(msg)
        if f_obj is not None:
            fid = int(f_obj.get("id", 0))
            if prog := self._msg_list._model.file_progress.get(fid):
                if prog.is_downloading_active and prog.expected_size > 0:
                    dl_mb = prog.downloaded_size / (1024 * 1024)
                    tot_mb = prog.expected_size / (1024 * 1024)
                    pct = int((prog.downloaded_size / prog.expected_size) * 100)
                    extras.append(f"Downloading {dl_mb:.1f} MB / {tot_mb:.1f} MB ({pct}%)")
                elif prog.is_downloading_completed:
                    extras.append("Downloaded")

        # Inline Keyboard Buttons
        rm = msg.get("reply_markup", {})
        if rm.get("@type") == "replyMarkupInlineKeyboard":
            btn_count = sum(len(row) for row in rm.get("rows", ()))
            if btn_count:
                extras.append("1 button" if btn_count == 1 else f"{btn_count} buttons")

        # Delivery / Read Status for outgoing messages
        if msg.get("is_outgoing"):
            sending = (msg.get("sending_state") or {}).get("@type")
            if sending == "messageSendingStatePending":
                extras.append("Sending...")
            elif sending == "messageSendingStateFailed":
                extras.append("Failed")
            else:
                chat = self._client.chats.get(self._chat_id or 0, {})
                last_read = int(chat.get("last_read_outbox_message_id", 0))
                extras.append("Read" if int(msg.get("id", 0)) <= last_read else "Sent")

        suffix = f". {', '.join(extras)}" if extras else ""
        selection = ". Selected" if int(msg.get("id", 0)) in self._selected_ids else ""
        reply_tag = ""
        if msg.get("reply_to"):
            reply_info = self._resolve_reply_info(msg)
            if reply_info and reply_info.get("sender") and reply_info.get("snippet"):
                reply_tag = f"Reply to {reply_info['sender']}: {reply_info['snippet']}. "
            elif reply_info and reply_info.get("sender"):
                reply_tag = f"Reply to {reply_info['sender']}. "
            else:
                reply_tag = "Reply. "
        fwd_tag = self._format_forward_tag(msg)
        if self._is_saved_messages():
            return f"{fwd_tag}{reply_tag}{body}{suffix}{selection}"
        return f"{sender_name}: {fwd_tag}{reply_tag}{body}{suffix}{selection}"

    def _format_forward_tag(self, msg: dict[str, Any]) -> str:
        fwd = msg.get("forward_info")
        if not isinstance(fwd, dict):
            return ""
        origin = fwd.get("origin") or {}
        otype = origin.get("@type", "")
        source = ""
        if otype == "messageOriginUser":
            uid = int(origin.get("sender_user_id", 0))
            user = self._client.users.get(uid, {})
            source = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or f"User {uid}"
        elif otype == "messageOriginChat":
            cid = int(origin.get("sender_chat_id", 0))
            source = self._client.chats.get(cid, {}).get("title", f"Chat {cid}")
            if sig := str(origin.get("author_signature", "")).strip():
                source = f"{source} ({sig})"
        elif otype == "messageOriginChannel":
            cid = int(origin.get("chat_id", 0))
            source = self._client.chats.get(cid, {}).get("title", f"Channel {cid}")
            if sig := str(origin.get("author_signature", "")).strip():
                source = f"{source} ({sig})"
        elif otype == "messageOriginHiddenUser":
            source = str(origin.get("sender_name", "")).strip()
        return f"Forwarded from {source}. " if source else "Forwarded. "

    @staticmethod
    def _format_duration(seconds: int) -> str:
        return format_duration(seconds)

    def _format_call(self, content: dict[str, Any], *, is_outgoing: bool) -> str:
        return format_call_summary(content, is_outgoing=is_outgoing)

    # --- Media Extraction & Spacebar Play/Pause/Resume ---

    @staticmethod
    def _extract_playable_file(msg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        content = msg.get("content", {})
        match content.get("@type"):
            case "messageVoiceNote":
                return (content.get("voice_note") or {}).get("voice"), "voice.ogg"
            case "messageVideoNote":
                return (content.get("video_note") or {}).get("video"), "video_note.mp4"
            case "messageAudio":
                a = content.get("audio") or {}
                return a.get("audio"), a.get("file_name") or "audio.mp3"
            case "messageVideo":
                v = content.get("video") or {}
                return v.get("video"), v.get("file_name") or "video.mp4"
            case _:
                return None, ""

    @staticmethod
    def _extract_downloadable_file(msg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        f_obj, name = ConversationPanel._extract_playable_file(msg)
        if f_obj is not None:
            return f_obj, name
        content = msg.get("content", {})
        match content.get("@type"):
            case "messageDocument":
                d = content.get("document", {})
                return d.get("document"), d.get("file_name") or "document"
            case "messagePhoto":
                sizes = content.get("photo", {}).get("sizes", [])
                if sizes:
                    return sizes[-1].get("photo"), "photo.jpg"
            case "messageAnimation":
                anim = content.get("animation", {})
                return anim.get("animation"), anim.get("file_name") or "animation.mp4"
        return None, ""

    def _extract_media_metadata(self, msg: dict[str, Any]) -> tuple[str, str, float]:
        """Return (title, artist, duration_sec) for a playable message."""
        content = msg.get("content", {})
        ctype = content.get("@type", "")
        sender = self._get_sender_name(msg)
        if ctype == "messageAudio":
            a = content.get("audio", {})
            title = str(a.get("title") or a.get("file_name") or "Audio")
            artist = str(a.get("performer") or sender)
            dur = float(a.get("duration") or 0.0)
            return title, artist, dur
        if ctype == "messageVoiceNote":
            v = content.get("voice_note", {})
            return f"Voice from {sender}", sender, float(v.get("duration") or 0.0)
        if ctype == "messageVideoNote":
            v = content.get("video_note", {})
            return f"Video note from {sender}", sender, float(v.get("duration") or 0.0)
        if ctype == "messageVideo":
            v = content.get("video", {})
            return str(v.get("file_name") or f"Video from {sender}"), sender, float(v.get("duration") or 0.0)
        return "NVGram Audio", sender, 0.0

    def play_adjacent_media(self, delta: int) -> bool:
        """Play the previous (delta=-1) or next (delta=+1) playable message in the chat."""
        messages = self._msg_list._model.messages
        if not messages:
            return False
        cur_id = self._audio_svc.loaded_message_id
        cur_idx = -1
        for idx, m in enumerate(messages):
            if m.get("@type") != "unread_separator" and int(m.get("id", 0)) == cur_id:
                cur_idx = idx
                break
        if cur_idx < 0:
            cur_idx = self._msg_list.get_selected_index()
        step = 1 if delta >= 0 else -1
        idx = cur_idx + step
        while 0 <= idx < len(messages):
            m = messages[idx]
            if m.get("@type") != "unread_separator":
                f_obj, _ = self._extract_playable_file(m)
                if f_obj is not None:
                    self._msg_list.select_row(idx)
                    mid = int(m["id"])
                    title, artist, dur = self._extract_media_metadata(m)
                    self._run_async(
                        self._download_and_toggle_play(
                            mid, f_obj, title=title, artist=artist, duration_hint=dur
                        )
                    )
                    return True
            idx += step
        return False

    def _toggle_play_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        file_obj, _ = self._extract_playable_file(msg)
        if file_obj is None:
            return
        mid = int(msg["id"])
        if self._audio_svc.loaded_message_id == mid and self._audio_svc.toggle_loaded_playback() is not None:
            return
        title, artist, dur = self._extract_media_metadata(msg)
        if self._chat_id is not None and mid > 0:
            self._run_async(self._chat_svc.mark_all_as_read(self._chat_id, [mid]))
        self._run_async(
            self._download_and_toggle_play(mid, file_obj, title=title, artist=artist, duration_hint=dur)
        )

    async def _download_and_toggle_play(
        self,
        message_id: int,
        file_obj: dict[str, Any],
        *,
        title: str = "",
        artist: str = "",
        duration_hint: float = 0.0,
    ) -> None:
        file_id = int(file_obj.get("id", 0))
        local = file_obj.get("local", {})
        path = str(local.get("path", ""))
        is_completed = bool(local.get("is_downloading_completed")) and bool(path) and Path(path).is_file()

        # If this message is already loaded (playing or paused), toggle without re-downloading.
        if self._audio_svc.loaded_message_id == message_id:
            await self._audio_svc.toggle_streaming_playback(
                message_id,
                file_id,
                initial_path=path,
                is_completed=is_completed,
                title=title,
                artist=artist,
                duration_hint=duration_hint,
            )
            return

        if not is_completed:
            try:
                started = await self._msg_svc.start_download_file(file_id, priority=32)
                s_local = started.get("local", {})
                path = str(s_local.get("path", "")) or path
                is_completed = bool(s_local.get("is_downloading_completed"))
            except Exception as err:
                await self._bus.publish(SpeechAnnounceRequested(f"Could not start media download. {plain(err)}", True))
                return

        try:
            await self._audio_svc.toggle_streaming_playback(
                message_id,
                file_id,
                initial_path=path,
                is_completed=is_completed,
                title=title,
                artist=artist,
                duration_hint=duration_hint,
            )
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Playback error. {plain(err)}", True))

    # --- Keyboard Shortcuts & Application Context Menu ---

    def _on_rate_limited(self, event: RateLimited) -> None:
        """Say that Telegram asked us to wait, and clear it when the wait ends."""
        if event.seconds > 0:
            self._active_action = f"Rate limited by Telegram, waiting {event.seconds}s"
            self._run_async(self._bus.publish(SpeechAnnounceRequested(
                f"Telegram is rate limiting. Waiting {event.seconds} seconds.", True,
            )))
        else:
            self._active_action = ""
        self._update_header()

    def _on_file_progress(self, event: FileDownloadProgress) -> None:
        self._msg_list._model.file_progress[event.file_id] = event
        for idx, m in enumerate(self._msg_list._model.messages):
            f_obj, name = self._extract_downloadable_file(m)
            if f_obj is not None and int(f_obj.get("id", 0)) == event.file_id:
                self.download_names[event.file_id] = name
                local = f_obj.setdefault("local", {})
                local["is_downloading_active"] = event.is_downloading_active
                if event.is_downloading_completed:
                    local["path"] = event.local_path
                    local["is_downloading_completed"] = True
                self._msg_list._model._text_cache.pop(int(m["id"]), None)
                self._msg_list._model.RowChanged(idx)
                if idx == self._msg_list.get_selected_index():
                    self._on_message_selected(m)
                break

    def _edge_is_waiting(self, code: int) -> bool:
        """Handle an arrow pressed past the end of the loaded window.

        Ignoring it silently is what makes the list feel frozen; say that the
        page is loading, once per fetch, and remember where the user wanted to
        go so the cursor continues when it lands.
        """
        messages = self._msg_list._model.messages
        if not messages:
            return False
        idx = self._msg_list.get_selected_index()
        if code == wx.WXK_DOWN:
            if idx < len(messages) - 1 or not self._loading_newer:
                return False
            self._pending_direction = 1
            text = "Loading newer messages"
        else:
            if idx > 0 or not self._loading_older:
                return False
            self._pending_direction = -1
            text = "Loading older messages"
        if not self._edge_announced:
            self._edge_announced = True
            self._run_async(self._bus.publish(SpeechAnnounceRequested(text, True)))
        return True

    def _continue_pending_direction(self) -> None:
        """Clear the edge state once a page lands, leaving the cursor alone.

        Moving the cursor for the user turned a fetch into a crawl: each row it
        moved was one more edge, which asked for another page. The rows are
        simply there now and the user moves through them.
        """
        self._pending_direction = 0
        self._edge_announced = False
        delta = self._pending_jump
        self._pending_jump = 0
        if not delta:
            return
        messages = self._msg_list._model.messages
        if not messages:
            return
        idx = self._msg_list.get_selected_index()
        target = max(0, min(len(messages) - 1, idx + delta))
        if target != idx:
            self._focus_message_row(target)

    def _on_msg_list_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_DOWN, wx.WXK_UP) and not event.HasAnyModifiers():
            if self._edge_is_waiting(code):
                return
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            wx.CallAfter(self._on_msg_context_menu, None)
            return
        if code == wx.WXK_TAB and not event.ShiftDown() and not event.ControlDown():
            self._on_message_selected(self._msg_list.get_selected_raw_message())
            children = self._action_focus_children()
            if children:
                children[0].SetFocus()
                return
            event.Skip()
            return
        if code == wx.WXK_SPACE and event.ControlDown():
            if not event.IsAutoRepeat():
                self._toggle_select_message()
        elif code == wx.WXK_SPACE:
            if not event.IsAutoRepeat():
                self._toggle_play_selected()
        elif code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            raw_msg = self._msg_list.get_selected_raw_message()
            if raw_msg and raw_msg.get("@type") == "unread_separator":
                self._jump_to_first_unread()
                return
            msg = self._msg_list.get_selected_message()
            if msg and msg.get("content", {}).get("@type") == "messagePoll":
                self._open_poll_selected()
            elif msg and msg.get("reply_markup", {}).get("@type") == "replyMarkupInlineKeyboard":
                self._open_bot_buttons()
            else:
                self._download_selected()
        elif event.AltDown() and code == wx.WXK_UP:
            self._jump_to_replied_message()
        elif event.AltDown() and code == wx.WXK_LEFT:
            if self._audio_svc.seek_relative(-5.0):
                self._run_async(self._bus.publish(SpeechAnnounceRequested("Back 5 seconds", True)))
        elif event.AltDown() and code == wx.WXK_RIGHT:
            if self._audio_svc.seek_relative(5.0):
                self._run_async(self._bus.publish(SpeechAnnounceRequested("Forward 5 seconds", True)))
        elif code == ord("]"):
            spd = self._audio_svc.cycle_playback_speed()
            self._run_async(self._bus.publish(SpeechAnnounceRequested(f"Speed {spd}x", True)))
        elif code == wx.WXK_END:
            self._go_to_newest_message()
        elif code == wx.WXK_HOME:
            self._go_to_first_message()
        elif code == wx.WXK_PAGEUP:
            self._page_move(-_PAGE_STEP)
        elif code == wx.WXK_PAGEDOWN:
            self._page_move(_PAGE_STEP)
        elif code == wx.WXK_DELETE:
            self._delete_selected()
        elif code == wx.WXK_F2 or (event.ControlDown() and code == ord("E")):
            self._edit_selected()
        elif event.GetModifiers() == (wx.MOD_CONTROL | wx.MOD_SHIFT) and code == ord("R"):
            self._reply_selected()
        elif event.GetModifiers() == wx.MOD_CONTROL and code == ord("R"):
            self._on_toggle_voice_record(None)
        elif event.GetModifiers() == wx.MOD_CONTROL and code == ord("V"):
            if not self._handle_clipboard_paste():
                event.Skip()
        elif event.ControlDown() and code == ord("C"):
            self._copy_selected()
        elif event.GetModifiers() == wx.MOD_CONTROL and code == ord("S"):
            self._save_as_selected()
        elif event.ControlDown() and code == ord("P"):
            self._pin_selected()
        elif event.ControlDown() and event.ShiftDown() and code == ord("N"):
            self._on_open_pinned(event)
        elif (
            ord("A") <= code <= ord("Z")
            and not event.ControlDown()
            and not event.AltDown()
            and not event.MetaDown()
        ):
            ch = chr(code) if event.ShiftDown() else chr(code).lower()
            self._focus_input_with_char(ch)
            return
        else:
            event.Skip()

    def _on_msg_list_char(self, event: wx.KeyEvent) -> None:
        if event.ControlDown() or event.AltDown() or event.MetaDown():
            event.Skip()
            return
        uc = event.GetUnicodeKey()
        if uc != wx.WXK_NONE and uc >= 32 and uc != 127:
            ch = chr(uc)
            if ch not in (" ", "]"):
                self._focus_input_with_char(ch)
                return
        event.Skip()

    def _focus_input_with_char(self, ch: str) -> None:
        if not ch or not self._input_ctrl.IsShown() or not self._input_ctrl.IsEnabled():
            return
        self._input_ctrl.SetFocus()
        self._input_ctrl.WriteText(ch)

    def _go_to_first_message(self) -> None:
        """Home: reach the first message of the chat.

        TDLib has no call that returns the earliest message directly:
        getChatMessageByDate answers 404 for a date before the chat existed
        (td_api.tl v1.8.71), so the start can only be reached by walking back.
        The cursor therefore moves to the oldest loaded message at once, so the
        key never feels dead, and the rest of the history is fetched behind it,
        with the rate-limit handling in the loop.
        """
        if self._chat_id is None or not self._msg_list._model.messages:
            return
        self._focus_message_row(0)
        if self._older_exhausted or self._loading_older:
            return
        self._run_async(self._jump_to_beginning(self._chat_id))

    async def _jump_to_beginning(self, chat_id: int) -> None:
        # Fast paths, in order of preference. Message ids start at 1 and
        # increase, so message 1 is the beginning of the chat.
        #
        # Offset 0 means "the messages before message 1" (TDLib normalises it to
        # offset -1 in MessagesManager::get_history_impl), which is empty on
        # exactly the chat where the jump matters. Offset -99 means "message 1
        # plus the 99 after it", which is the first message and a page forward
        # from it in one legal request. Both are tried once before walking.
        for offset in (_NEWER_OFFSET, 0):
            try:
                page = await self._msg_svc.get_chat_history(
                    chat_id, from_message_id=1, offset=offset, limit=_PAGE_SIZE
                )
            except Exception:
                page = []
            earliest = sorted(
                [m for m in page if int(m.get("id", 0) or 0) > 0],
                key=lambda m: int(m["id"]),
            )
            if earliest:
                wx.CallAfter(self._apply_beginning, chat_id, earliest)
                return
        # Otherwise walk back a page at a time.
        oldest = self._msg_list.oldest_message_id()
        for _ in range(_HOME_MAX_PAGES):
            if chat_id != self._chat_id or oldest <= 0:
                break
            page = await self._msg_svc.get_chat_history(
                chat_id, from_message_id=oldest, limit=_PAGE_SIZE
            )
            fresh = [m for m in page if int(m.get("id", 0)) < oldest]
            if not fresh:
                self._older_exhausted = True
                break
            fresh.sort(key=lambda m: int(m["id"]))
            oldest = int(fresh[0]["id"])
            wx.CallAfter(self._msg_list.prepend_messages, fresh)
        wx.CallAfter(self._finish_jump_to_beginning, chat_id)

    def _apply_beginning(self, chat_id: int, earliest: list[dict[str, Any]]) -> None:
        """Land on the start of the chat from the id-1 fast path."""
        if chat_id != self._chat_id:
            return
        present = {m["id"] for m in self._msg_list._model.messages}
        fresh = [m for m in earliest if m["id"] not in present]
        if fresh:
            self._msg_list.prepend_messages(fresh)
        self._older_exhausted = True
        self._focus_message_row(0)
        self._run_async(self._bus.publish(SpeechAnnounceRequested(
            "Beginning of the chat.", True,
        )))

    def _finish_jump_to_beginning(self, chat_id: int) -> None:
        if chat_id != self._chat_id or not self._msg_list._model.messages:
            return
        if not self._older_exhausted:
            self._run_async(self._bus.publish(SpeechAnnounceRequested(
                f"Loaded the previous {_HOME_MAX_PAGES * _PAGE_SIZE} messages. "
                "Press Home again for earlier ones.",
                True,
            )))
        self._focus_message_row(0)

    def _page_move(self, delta: int) -> None:
        """Page Up / Page Down: move a screenful, fetching what is missing."""
        if self._chat_id is None:
            return
        messages = self._msg_list._model.messages
        idx = self._msg_list.get_selected_index()
        if not messages or idx < 0:
            return
        target = idx + delta
        if 0 <= target < len(messages):
            self._focus_message_row(target)
            return
        self._pending_jump = delta
        if delta > 0:
            self._on_reach_bottom()
        else:
            self._on_reach_top()
        if not (self._loading_newer or self._loading_older):
            # Nothing to fetch: the chat ends here, so go as far as it goes.
            self._pending_jump = 0
            self._focus_message_row(max(0, min(len(messages) - 1, target)))

    def _go_to_newest_message(self) -> None:
        """End: reach the newest message, fetching it when the window is stale.

        The list only loads older history, so a chat opened at the unread
        boundary ends short of the newest message and End used to stop at the
        last loaded row.
        """
        if self._chat_id is None:
            return
        messages = self._msg_list._model.messages
        chat = self._client.chats.get(self._chat_id, {}) or {}
        last = chat.get("last_message") or {}
        newest_known = int(last.get("id", 0) or 0)
        # Only a known, loaded newest message is proof the cursor can just move.
        # When the chat's last message id is not known here, the window may well
        # be short of it, so reload rather than stopping at the last loaded row.
        if messages and newest_known > 0 and newest_loaded_id(messages) >= newest_known:
            self._focus_message_row(len(messages) - 1)
            return
        self._run_async(self._jump_to_most_recent(self._chat_id))

    def _on_msg_context_menu(self, _event: wx.ContextMenuEvent | None) -> None:
        if not self or self.IsBeingDeleted():
            return
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        menu = self._build_message_menu(msg)
        popup_menu_at(self._msg_list, menu)

    def _build_message_menu(self, msg: dict[str, Any]) -> wx.Menu:
        """Clean, flat Unigram-style per-message context menu."""
        menu = wx.Menu()
        playable, _ = self._extract_playable_file(msg)
        downloadable, _ = self._extract_downloadable_file(msg)
        mid_int = int(msg.get("id", 0))
        has_inline_kb = msg.get("reply_markup", {}).get("@type") == "replyMarkupInlineKeyboard"
        is_poll = msg.get("content", {}).get("@type") == "messagePoll"
        has_reply = bool(msg.get("reply_to"))
        can_comments = bool(msg.get("can_get_message_thread", False)) or int(
            msg.get("interaction_info", {}).get("reply_info", {}).get("reply_count", 0)
        ) > 0
        can_viewers = self._can_see_viewers(msg)
        can_edit = bool(msg.get("can_be_edited", False)) if "can_be_edited" in msg else bool(
            msg.get("is_outgoing", False)
        )

        m_reply = menu.Append(wx.ID_ANY, "&Reply\tCtrl+Shift+R")
        menu.Bind(wx.EVT_MENU, lambda _e: self._reply_selected(), m_reply)
        m_quote = menu.Append(wx.ID_ANY, "Reply with &Quote...")
        menu.Bind(wx.EVT_MENU, lambda _e: self._quote_reply_selected(), m_quote)
        if can_edit:
            item = menu.Append(wx.ID_ANY, "&Edit\tCtrl+E")
            menu.Bind(wx.EVT_MENU, lambda _e: self._edit_selected(), item)
        if self._can_pin_message(msg):
            item = menu.Append(wx.ID_ANY, "P&in\tCtrl+P")
            menu.Bind(wx.EVT_MENU, lambda _e: self._pin_selected(), item)
        m_copy = menu.Append(wx.ID_ANY, "&Copy text\tCtrl+C")
        menu.Bind(wx.EVT_MENU, lambda _e: self._copy_selected(), m_copy)
        item = menu.Append(wx.ID_ANY, "Copy &link")
        menu.Bind(wx.EVT_MENU, lambda _e: self._copy_link_selected(), item)
        msg_raw_text = (
            str((msg.get("content") or {}).get("text", {}).get("text", "") or "")
            + "\n"
            + str((msg.get("content") or {}).get("caption", {}).get("text", "") or "")
        )
        invite_url = extract_invite_link(msg_raw_text)
        if invite_url:
            m_inv = menu.Append(wx.ID_ANY, "Copy &Invite Link")
            menu.Bind(
                wx.EVT_MENU,
                lambda _e, u=invite_url: self._put_clipboard_and_announce(u, "Invite link copied"),
                m_inv,
            )
        m_fwd = menu.Append(wx.ID_ANY, "&Forward...")
        menu.Bind(wx.EVT_MENU, lambda _e: self._forward_selected(), m_fwd)
        menu.AppendSubMenu(self._build_reaction_menu(msg), "Re&act")
        if has_reply:
            item = menu.Append(wx.ID_ANY, "&Jump to replied message\tAlt+Up")
            menu.Bind(wx.EVT_MENU, lambda _e: self._jump_to_replied_message(), item)
        item = menu.Append(
            wx.ID_ANY,
            "&Unselect message\tCtrl+Space"
            if mid_int in self._selected_ids
            else "&Select message\tCtrl+Space",
        )
        menu.Bind(wx.EVT_MENU, lambda _e: self._toggle_select_message(), item)
        if playable is not None:
            is_playing = self._audio_svc.playing_message_id == mid_int
            item = menu.Append(wx.ID_ANY, "&Pause\tSpace" if is_playing else "&Play\tSpace")
            menu.Bind(wx.EVT_MENU, lambda _e: self._toggle_play_selected(), item)
        if has_inline_kb:
            item = menu.Append(wx.ID_ANY, "&Bot buttons")
            menu.Bind(wx.EVT_MENU, lambda _e: self._open_bot_buttons(), item)
        if is_poll:
            item = menu.Append(wx.ID_ANY, "&Vote in poll\tEnter")
            menu.Bind(wx.EVT_MENU, lambda _e: self._open_poll_selected(), item)
        if can_comments:
            item = menu.Append(wx.ID_ANY, "Co&mments")
            menu.Bind(wx.EVT_MENU, lambda _e: self._open_comments_selected(), item)
        if downloadable is not None:
            item = menu.Append(wx.ID_ANY, "Do&wnload\tEnter")
            menu.Bind(wx.EVT_MENU, lambda _e: self._download_selected(), item)
            item = menu.Append(wx.ID_ANY, "&Open in system viewer")
            menu.Bind(wx.EVT_MENU, lambda _e: self._open_in_system_viewer(), item)
            item = menu.Append(wx.ID_ANY, "Sa&ve as\tCtrl+S")
            menu.Bind(wx.EVT_MENU, lambda _e: self._save_as_selected(), item)
        if can_viewers:
            count = self._viewer_counts.get(mid_int)
            label = f"Read b&y {count}" if count is not None else "Read b&y..."
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda _e: self._show_who_read(), item)
        chat_obj = self._client.chats.get(self._chat_id or 0, {})
        if (
            bool(msg.get("is_outgoing", False))
            and (chat_obj.get("type") or {}).get("@type") == "chatTypePrivate"
            and mid_int > 0
            and not msg.get("sending_state")
        ):
            item = menu.Append(wx.ID_ANY, "Read &time...")
            menu.Bind(wx.EVT_MENU, lambda _e: self._show_read_date(), item)
        frame = wx.GetTopLevelParent(self)
        if msg.get("sending_state") and hasattr(frame, "integrated"):
            item = menu.Append(wx.ID_ANY, "Re&try sending")
            menu.Bind(wx.EVT_MENU, lambda _e: frame.integrated.retry(), item)
        if self._can_delete_message(msg):
            m_delete = menu.Append(wx.ID_ANY, "&Delete\tDel")
            menu.Bind(wx.EVT_MENU, lambda _e: self._delete_selected(), m_delete)
        return menu

    def _build_reaction_menu(self, msg: dict[str, Any]) -> wx.Menu:
        menu = wx.Menu()
        chosen = self._chosen_reactions(msg)
        quick = {"👍": ("Thumbs up", "T"), "❤️": ("Heart", "H"), "😂": ("Laugh", "L"),
                 "🔥": ("Fire", "F"), "👏": ("Applause", "A")}
        for emoji in dict.fromkeys([*quick, *chosen]):
            name, key = quick.get(emoji, ("reaction", ""))
            verb = "Remove " if emoji in chosen else "Add "
            label = f"{verb}&{name} {emoji}" if key else f"{verb}{name} {emoji}"
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda e, em=emoji: self._react_selected(em), item)
        m_more = menu.Append(wx.ID_ANY, "&More reactions...")
        menu.Bind(wx.EVT_MENU, lambda _e: self._more_reactions(), m_more)
        return menu

    @staticmethod
    def _can_delete_message(msg: dict[str, Any]) -> bool:
        return bool(msg.get("can_be_deleted_only_for_self", True)) or bool(
            msg.get("can_be_deleted_for_all_users", False)
        )

    @staticmethod
    def _can_see_viewers(msg: dict[str, Any]) -> bool:
        """getMessageViewers is only callable when TDLib says so (td_api.tl)."""
        return bool(msg.get("can_get_viewers", False))

    def _can_pin_message(self, msg: dict[str, Any]) -> bool:
        can_pin = bool(msg.get("can_be_pinned", True))
        chat = self._client.chats.get(self._chat_id or 0, {})
        ctype = chat.get("type", {})
        if ctype.get("@type") == "chatTypeBasicGroup":
            bg = self._client.basic_groups.get(int(ctype.get("basic_group_id", 0)), {})
            bst = (bg.get("status") or {}).get("@type", "")
            if bst == "chatMemberStatusCreator":
                return can_pin
            if bst == "chatMemberStatusAdministrator":
                return can_pin and bool(((bg.get("status") or {}).get("rights") or {}).get("can_pin_messages", False))
            return can_pin and bool((chat.get("permissions") or {}).get("can_pin_messages", False))
        if ctype.get("@type") != "chatTypeSupergroup":
            return can_pin
        sg = self._client.supergroups.get(int(ctype.get("supergroup_id", 0)), {})
        status = sg.get("status", {})
        stype = status.get("@type", "")
        if stype == "chatMemberStatusCreator":
            return can_pin
        if stype == "chatMemberStatusAdministrator":
            return can_pin and bool((status.get("rights") or {}).get("can_pin_messages", False))
        return can_pin and bool((chat.get("permissions") or {}).get("can_pin_messages", False))

    def _reply_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        self._reply_to_id = int(msg["id"])
        self._reply_quote = ""
        snippet = self._format_message(msg)[:80]
        self._reply_banner.SetLabel(f"Replying to: {snippet}")
        self._reply_panel.Show()
        self._msg_label.SetLabel("&Reply:")
        self.Layout()
        self._input_ctrl.SetFocus()

    def _quote_reply_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        content = msg.get("content", {})
        ft = content.get("text") or content.get("caption") or {}
        default_text = str(ft.get("text", "")).strip() or self._format_message(msg)
        dlg = wx.TextEntryDialog(
            self, "Edit text to quote in your reply:", "Reply with Quote", default_text
        )
        if dlg.ShowModal() == wx.ID_OK and dlg.GetValue().strip():
            self._reply_to_id = int(msg["id"])
            self._reply_quote = dlg.GetValue().strip()
            self._reply_banner.SetLabel(f"Quoting: {self._reply_quote[:80]}")
            self._reply_panel.Show()
            self._msg_label.SetLabel("&Reply:")
            self.Layout()
            self._input_ctrl.SetFocus()
        dlg.Destroy()

    def _cancel_reply(self) -> None:
        self._reply_to_id = 0
        self._reply_quote = ""
        self._reply_panel.Hide()
        self._msg_label.SetLabel("&Message:")
        self.Layout()

    def _toggle_select_message(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        mid = int(msg["id"])
        if mid in self._selected_ids:
            self._selected_ids.remove(mid)
            spoken = "Unselected"
        else:
            self._selected_ids.add(mid)
            spoken = f"Selected ({len(self._selected_ids)} total)"
        self._msg_list._model.refresh_message_id(mid)
        self._run_async(self._bus.publish(SpeechAnnounceRequested(spoken, True)))

    def _jump_to_first_unread(self) -> None:
        messages = self._msg_list._model.messages
        for idx, m in enumerate(messages):
            if m.get("@type") == "unread_separator":
                target_idx = idx + 1 if idx + 1 < len(messages) else idx
                self._msg_list.select_row(target_idx)
                self._msg_list.SetFocus()
                return

    def _mark_chat_as_read_from_separator(self) -> None:
        if self._chat_id is None:
            return
        messages = self._msg_list._model.messages
        msg_ids = [int(m["id"]) for m in messages if int(m.get("id", 0)) > 0]
        if msg_ids:
            self._run_async(self._chat_svc.mark_all_as_read(self._chat_id, [msg_ids[-1]]))
        sep_idx = next(
            (i for i, m in enumerate(messages) if m.get("@type") == "unread_separator"),
            None,
        )
        if sep_idx is not None:
            remaining = [m for m in messages if m.get("@type") != "unread_separator"]
            target_idx = min(sep_idx, len(remaining) - 1) if remaining else None
            self._msg_list.set_messages(remaining, select_last=False, select_index=target_idx)
        self._msg_list.SetFocus()
        self._run_async(self._bus.publish(SpeechAnnounceRequested("Marked as read", True)))

    def _jump_to_replied_message(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        reply_to = msg.get("reply_to", {})
        if not isinstance(reply_to, dict):
            return
        target_id = int(reply_to.get("message_id", 0))
        reply_chat_id = int(reply_to.get("chat_id", 0))
        self._jump_to_message_id(target_id, reply_chat_id)

    def _jump_to_message_id(self, target_id: int, reply_chat_id: int = 0, *, remember: bool = True) -> None:
        if self._chat_id is None or target_id <= 0:
            return
        if reply_chat_id in (0, self._chat_id):
            origin = self._msg_list.get_selected_message()
            if remember and origin and origin["id"] > 0 and origin["id"] != target_id:
                self.jump_history = [*self.jump_history[-29:], origin["id"]]
            for idx, m in enumerate(self._msg_list._model.messages):
                if m.get("@type") != "unread_separator" and int(m.get("id", 0)) == target_id:
                    self._focus_message_row(idx)
                    return
            self._run_async(self._fetch_and_jump_to_message(self._chat_id, target_id))
            return
        wx.CallAfter(self._msg_list.SetFocus)
        self._run_async(self._fetch_and_announce_reply(reply_chat_id, target_id))

    def _focus_message_row(self, idx: int) -> None:
        messages = self._msg_list._model.messages
        if not (0 <= idx < len(messages)):
            return
        msg = messages[idx]
        target_id = int(msg.get("id", 0) or 0)
        cid = self._chat_id
        tid = self._message_thread_id
        self._jump_speech_seq = getattr(self, "_jump_speech_seq", 0) + 1
        seq = self._jump_speech_seq
        wx.CallAfter(self._finish_jump_focus, idx, target_id, cid, tid, seq)

    def _finish_jump_focus(
        self,
        idx: int,
        target_id: int = 0,
        cid: int | None = None,
        tid: int | None = None,
        seq: int = 0,
    ) -> None:
        if not self or not self._msg_list:
            return
        if cid is not None and (cid != self._chat_id or tid != self._message_thread_id):
            return
        messages = self._msg_list._model.messages
        if target_id:
            resolved_idx = next(
                (i for i, m in enumerate(messages) if int(m.get("id", 0) or 0) == target_id),
                -1,
            )
            if resolved_idx < 0:
                return
            idx = resolved_idx
        elif not (0 <= idx < len(messages)):
            return
        msg = messages[idx]
        # GTK can restore its previous keyboard cursor on focus.
        self._msg_list.SetFocus()
        self._msg_list.select_row(idx)
        self._on_message_selected(msg)
        self._remember_anchor()
        if msg is not None:
            text = self._format_message(msg)
            wx.CallLater(
                40,
                lambda t=text, s=seq, mid=target_id: self._speak_jump_if_current(t, s, mid),
            )

    def _speak_jump_if_current(self, text: str, seq: int, target_id: int) -> None:
        if not self or self.IsBeingDeleted() or not self._msg_list:
            return
        if seq and seq != getattr(self, "_jump_speech_seq", 0):
            return
        cur = self._msg_list.get_selected_raw_message()
        if target_id and (cur is None or int(cur.get("id", 0) or 0) != target_id):
            return
        self._bus.publish_soon(SpeechAnnounceRequested(text, True))

    async def _fetch_and_jump_to_message(self, chat_id: int, target_id: int) -> None:
        try:
            msgs = await self._msg_svc.get_chat_history(
                chat_id, from_message_id=target_id, offset=-25, limit=50
            )
            ordered = list(reversed(msgs))
            if any(int(m.get("id", -1)) == target_id for m in ordered):
                wx.CallAfter(self._apply_jumped_history, chat_id, ordered, target_id)
                return
        except Exception:
            pass
        await self._fetch_and_announce_reply(chat_id, target_id)

    def _apply_jumped_history(
        self, chat_id: int, ordered: list[dict[str, Any]], target_id: int
    ) -> None:
        if self._chat_id != chat_id or not ordered:
            return
        target_idx = next(
            (i for i, m in enumerate(ordered) if int(m.get("id", -1)) == target_id),
            -1,
        )
        if target_idx < 0:
            return
        self._msg_list.set_messages(ordered, select_last=False, select_index=target_idx)
        self._focus_message_row(target_idx)

    async def _fetch_and_announce_reply(self, chat_id: int, message_id: int) -> None:
        try:
            m = await self._msg_svc.get_message(chat_id, message_id)
            wx.CallAfter(self._announce_message, m)
        except Exception:
            await self._bus.publish(SpeechAnnounceRequested("Original message not found", True))

    def _announce_message(self, m: dict[str, Any]) -> None:
        text = self._format_message(m)
        self._run_async(self._bus.publish(SpeechAnnounceRequested(f"Replied message: {text}", True)))

    def _open_poll_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        if msg.get("content", {}).get("@type") != "messagePoll":
            return
        dlg = ViewPollDialog(self, self._chat_id, msg, self._msg_svc, self._run_async, client=self._client)
        dlg.ShowModal()
        dlg.Destroy()

    def _show_read_date(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        self._run_async(self._fetch_read_date(self._chat_id, int(msg["id"])))

    async def _fetch_read_date(self, chat_id: int, message_id: int) -> None:
        try:
            res = await self._msg_svc.get_message_read_date(chat_id, message_id)
            label = format_message_read_date(res)
            wx.CallAfter(wx.MessageBox, label, "Message Read Time", wx.OK | wx.ICON_INFORMATION, self)
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Read time unavailable. {plain(err)}", True))

    def _show_who_read(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        self._run_async(self._fetch_who_read(self._chat_id, int(msg["id"])))

    async def _fetch_who_read(self, chat_id: int, message_id: int) -> None:
        try:
            viewers = await self._msg_svc.get_message_viewers(chat_id, message_id)
            self._viewer_counts[message_id] = len(viewers)
            names = [
                self._client.users.get(int(v.get("user_id", 0)), {}).get("first_name", f"User {v.get('user_id')}")
                for v in viewers
            ]
            msg = "Read by: " + (", ".join(names) if names else "Nobody yet")
            wx.CallAfter(wx.MessageBox, msg, "Message Viewers", wx.OK | wx.ICON_INFORMATION, self)
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Viewers unavailable. {plain(err)}", True))

    def _more_reactions(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        self._run_async(self._pick_reaction(self._chat_id, int(msg["id"])))

    async def _pick_reaction(self, chat_id: int, message_id: int) -> None:
        try:
            emojis = await self._msg_svc.get_available_reactions(chat_id, message_id)
            if emojis:
                wx.CallAfter(self._show_reaction_picker, chat_id, message_id, emojis)
            else:
                await self._bus.publish(SpeechAnnounceRequested("No emoji reactions available.", True))
        except Exception as exc:
            await self._bus.publish(SpeechAnnounceRequested(f"Cannot load reactions. {plain(exc)}", True))

    def _show_reaction_picker(self, chat_id: int, message_id: int, emojis: list[str]) -> None:
        if not self or chat_id != self._chat_id:
            return
        msg = next((m for m in self._msg_list._model.messages if m["id"] == message_id), None)
        if not msg:
            return
        chosen = self._chosen_reactions(msg)
        labels = [("Remove " if e in chosen else "Add ") + e for e in emojis]
        dlg = wx.SingleChoiceDialog(self, "Choose reaction:", "Reactions", labels)
        if dlg.ShowModal() == wx.ID_OK:
            em = emojis[dlg.GetSelection()]
            self._run_async(self._change_reaction(chat_id, message_id, em, em in chosen))
        dlg.Destroy()

    def _open_in_system_viewer(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        f_obj, _ = self._extract_downloadable_file(msg)
        if f_obj is None:
            return
        path = f_obj.get("local", {}).get("path", "")
        if path and Path(path).is_file():
            _safe_launch_local_file(self, path)
        else:
            self._download_selected()

    def _edit_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        if msg.get("can_be_edited") is False:
            self._run_async(
                self._bus.publish(SpeechAnnounceRequested("This message cannot be edited", True))
            )
            return
        current = msg.get("content", {}).get("text", {}).get("text", "")
        with wx.TextEntryDialog(
            self,
            "Edit message:",
            "Edit Message",
            current,
            style=wx.OK | wx.CANCEL | wx.TE_MULTILINE,
        ) as dlg:
            dlg.SetSize((460, 260))
            if dlg.ShowModal() != wx.ID_OK:
                return
            new_text = dlg.GetValue()
        if new_text and new_text != current:
            if _msg_utf16_len(normalize_message_newlines(new_text)) > 4096:
                self._run_async(
                    self._bus.publish(
                        SpeechAnnounceRequested(
                            "Edited message exceeds Telegram's 4,096 character limit.", True
                        )
                    )
                )
                return
            self._run_async(
                self._msg_svc.edit_message_text(
                    self._chat_id, int(msg["id"]), normalize_message_newlines(new_text)
                )
            )

    def _copy_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        text = msg.get("content", {}).get("text", {}).get("text", "") or self._format_message(msg)
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            self._run_async(self._bus.publish(SpeechAnnounceRequested("Copied to clipboard", False)))

    def _copy_link_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        mid = int(msg.get("id", 0))
        if mid <= 0:
            return
        self._run_async(self._copy_message_link_async(self._chat_id, mid))

    async def _copy_message_link_async(self, chat_id: int, message_id: int) -> None:
        try:
            link = await self._msg_svc.get_message_link(
                chat_id,
                message_id,
                in_message_thread=self._message_thread_id > 0,
            )
            if not link:
                await self._bus.publish(
                    SpeechAnnounceRequested("No link available for this message", True)
                )
                return
            wx.CallAfter(self._put_clipboard_and_announce, link, "Link copied")
        except Exception:
            await self._bus.publish(
                SpeechAnnounceRequested("No link available for this message", True)
            )

    def _put_clipboard_and_announce(self, text: str, announcement: str) -> None:
        if text and wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            self._run_async(self._bus.publish(SpeechAnnounceRequested(announcement, True)))

    def _forward_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        ids = sorted(self._selected_ids) if self._selected_ids else [int(msg["id"])]
        dlg = ForwardDialog(
            self,
            len(ids),
            self._client,
            self._chat_svc,
            self._run_async,
        )
        if dlg.ShowModal() == wx.ID_OK:
            targets = dlg.get_selected_targets()
            send_copy, remove_caption = dlg.get_options()
            if targets:
                self._run_async(
                    self._forward_to_targets(
                        self._chat_id,
                        ids,
                        targets,
                        send_copy=send_copy,
                        remove_caption=remove_caption,
                    )
                )
        dlg.Destroy()

    def _clear_selected_ids_and_refresh(self, ids: list[int] | None = None) -> None:
        target_ids = set(ids) if ids is not None else set(self._selected_ids)
        if not target_ids:
            return
        self._selected_ids.difference_update(target_ids)
        model = self._msg_list._model
        for idx, m in enumerate(model.messages):
            mid = int(m.get("id", 0) or 0)
            if mid in target_ids:
                model._text_cache.pop(mid, None)
                model.RowChanged(idx)

    async def _forward_to_targets(
        self,
        from_chat_id: int,
        message_ids: list[int],
        targets: list[ForwardTarget],
        *,
        send_copy: bool = False,
        remove_caption: bool = False,
    ) -> None:
        sent: list[str] = []
        failed_labels: list[str] = []
        failed_targets: list[ForwardTarget] = []
        for target in targets:
            try:
                cid = target.chat_id
                if cid == 0 and target.user_id > 0:
                    chat = await self._chat_svc.open_or_create_private_chat(target.user_id)
                    cid = int(chat.get("id", 0))
                if not cid:
                    failed_labels.append(target.label)
                    failed_targets.append(target)
                    continue
                await self._msg_svc.forward_messages(
                    cid,
                    from_chat_id,
                    message_ids,
                    send_copy=send_copy,
                    remove_caption=remove_caption,
                )
                sent.append(target.label)
            except Exception as exc:
                failed_labels.append(f"{target.label} ({plain(exc)})")
                failed_targets.append(target)
        if sent:
            wx.CallAfter(self._clear_selected_ids_and_refresh, message_ids)
        if sent and not failed_labels:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Forwarded to {len(sent)} recipient(s)", True)
            )
        elif failed_targets:
            summary = (
                f"Forwarded to {len(sent)} recipient(s). Failed: {', '.join(failed_labels)}"
                if sent
                else f"Could not forward message. Failed: {', '.join(failed_labels)}"
            )
            await self._bus.publish(SpeechAnnounceRequested(summary, True))
            wx.CallAfter(
                self._prompt_retry_forward,
                from_chat_id,
                message_ids,
                failed_targets,
                summary,
                send_copy,
                remove_caption,
            )

    def _prompt_retry_forward(
        self,
        from_chat_id: int,
        message_ids: list[int],
        failed_targets: list[ForwardTarget],
        summary: str,
        send_copy: bool,
        remove_caption: bool,
    ) -> None:
        if not self or self.IsBeingDeleted() or not failed_targets:
            return
        if (
            wx.MessageBox(
                f"{summary}\n\nRetry forwarding to the failed recipient(s)?",
                "Forward Failed",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            == wx.YES
        ):
            self._run_async(
                self._forward_to_targets(
                    from_chat_id,
                    message_ids,
                    failed_targets,
                    send_copy=send_copy,
                    remove_caption=remove_caption,
                )
            )

    def _pin_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        mid = int(msg["id"])
        cid = self._chat_id
        if msg.get("is_pinned"):
            self._run_async(self._toggle_pin_async(cid, mid, pin=False))
        else:
            self._run_async(self._toggle_pin_async(cid, mid, pin=True))

    async def _toggle_pin_async(self, chat_id: int, message_id: int, *, pin: bool) -> None:
        try:
            if pin:
                await self._msg_svc.pin_message(chat_id, message_id)
                await self._bus.publish(SpeechAnnounceRequested("Message pinned", False))
            else:
                await self._chat_svc.unpin_message(chat_id, message_id)
                await self._bus.publish(SpeechAnnounceRequested("Message unpinned", False))
            await self._refresh_pinned_bar(chat_id)
        except Exception as exc:
            await self._bus.publish(SpeechAnnounceRequested(f"Pin failed. {plain(exc)}", True))

    @staticmethod
    def _chosen_reactions(msg):
        info = (msg.get("interaction_info") or {}).get("reactions") or {}
        return [r["type"]["emoji"] for r in info.get("reactions", [])
                if r.get("is_chosen") and r.get("type", {}).get("emoji")]

    async def _change_reaction(self, chat_id, mid, emoji, remove):
        try:
            action = self._msg_svc.remove_reaction if remove else self._msg_svc.add_reaction
            await action(chat_id, mid, emoji)
            message = "Reaction removed" if remove else "Reaction added"
        except Exception as exc:
            message = f"Reaction failed. {plain(exc)}"
        await self._bus.publish(SpeechAnnounceRequested(message, True))

    def _react_selected(self, emoji: str) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is not None and self._chat_id is not None:
            self._run_async(self._change_reaction(self._chat_id, int(msg["id"]), emoji, emoji in self._chosen_reactions(msg)))

    def _download_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        f_obj, name = self._extract_downloadable_file(msg)
        if f_obj is not None:
            self.download_names[int(f_obj["id"])] = name
            self._run_async(self._msg_svc.start_download_file(int(f_obj["id"])))

    def _delete_local_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        f_obj, _ = self._extract_downloadable_file(msg)
        if f_obj is not None:
            fid = int(f_obj["id"])
            self._msg_list._model.file_progress.pop(fid, None)
            self._run_async(self._msg_svc.delete_file(fid))
            self._msg_list._model.refresh_message_id(int(msg["id"]))

    def _save_as_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None:
            return
        f_obj, default_name = self._extract_downloadable_file(msg)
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

    def _delete_selected(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        ids = sorted(self._selected_ids) if self._selected_ids else [int(msg["id"])]
        by_id = {int(m.get("id", 0)): m for m in self._msg_list._model.messages}
        target_msgs = [by_id[mid] for mid in ids if mid in by_id] or [msg]
        can_revoke = all(bool(m.get("can_be_deleted_for_all_users", False)) for m in target_msgs)
        can_self = all(
            bool(m.get("can_be_deleted_only_for_self", True))
            or bool(m.get("can_be_deleted_for_all_users", False))
            for m in target_msgs
        )
        if not can_self and not can_revoke:
            self._bus.publish_soon(SpeechAnnounceRequested("Cannot delete selected message(s).", True))
            return

        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {}).get("@type", "")
        if ctype == "chatTypePrivate":
            peer = chat.get("title") or "the other person"
            revoke_label = f"Also delete for {peer}"
        else:
            revoke_label = "Delete for everyone"

        dlg = wx.Dialog(self, title="Confirm Delete", size=(380, -1))
        root = wx.BoxSizer(wx.VERTICAL)
        prompt = f"Delete {len(ids)} message(s)?" if len(ids) > 1 else "Delete this message?"
        root.Add(wx.StaticText(dlg, label=prompt), 0, wx.ALL | wx.EXPAND, 12)
        revoke_cb: wx.CheckBox | None = None
        if can_revoke:
            revoke_cb = wx.CheckBox(dlg, label=revoke_label)
            revoke_cb.SetValue(True)
            root.Add(revoke_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        btns = dlg.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns:
            ok_btn = dlg.FindWindow(wx.ID_OK)
            if ok_btn is not None:
                ok_btn.SetLabel("Delete")
            root.Add(btns, 0, wx.ALL | wx.EXPAND, 10)
        dlg.SetSizerAndFit(root)
        dlg.CentreOnParent()
        try:
            if dlg.ShowModal() == wx.ID_OK:
                revoke = revoke_cb.GetValue() if revoke_cb is not None else False
                cid = self._chat_id
                future = self._run_async(self._delete_messages_async(cid, ids, revoke))
                if future is None:
                    self._clear_selected_ids_and_refresh(ids)
        finally:
            dlg.Destroy()

    async def _delete_messages_async(self, chat_id: int, ids: list[int], revoke: bool) -> None:
        try:
            await self._msg_svc.delete_messages(chat_id, ids, revoke=revoke)
        except Exception as exc:
            await self._bus.publish(
                SpeechAnnounceRequested(f"Delete failed. {plain(exc)}", True)
            )
            return
        wx.CallAfter(self._clear_selected_ids_and_refresh, ids)
        self._audio_svc.play_earcon("delete")

    # --- Composer & Header Actions ---

    def _build_attach_menu(self) -> wx.Menu:
        """Unigram-style Attach menu containing all supported composer attachments."""
        menu = wx.Menu()
        m_file = menu.Append(wx.ID_ANY, "&Photo, Video, or File...\tCtrl+O")
        m_poll = menu.Append(wx.ID_ANY, "Po&ll / Quiz...")
        m_sticker = menu.Append(wx.ID_ANY, "&Sticker...")
        m_gif = menu.Append(wx.ID_ANY, "&GIF...")
        m_sched = menu.Append(wx.ID_ANY, "S&chedule / Send Silently...")
        m_queue = menu.Append(wx.ID_ANY, "View Scheduled &Queue...")

        menu.Bind(wx.EVT_MENU, lambda _e: self._pick_and_send_files(), m_file)
        menu.Bind(wx.EVT_MENU, self._on_create_poll, m_poll)
        menu.Bind(wx.EVT_MENU, self._on_open_stickers, m_sticker)
        menu.Bind(wx.EVT_MENU, self._on_open_gifs, m_gif)
        menu.Bind(wx.EVT_MENU, self._on_schedule_send, m_sched)
        menu.Bind(wx.EVT_MENU, self._on_view_scheduled_queue, m_queue)
        return menu

    def _on_attach_file(self, _event: wx.Event) -> None:
        if self._chat_id is None:
            return
        menu = self._build_attach_menu()
        popup_menu_at(self._attach_btn, menu, from_button=True)

    def _pick_and_send_files(self) -> None:
        if self._chat_id is None:
            return
        paths = prompt_open_files(self, "Attach File(s) to Send", multiple=True)
        if not paths:
            return
        caption = self._prompt_attachment_caption(paths, "Attachment Caption")
        if caption is None:
            return
        self._send_files(paths, caption)

    def _send_files(self, paths: list[str], caption: str = "") -> None:
        if self._chat_id is None or not paths:
            return
        reply_id = self._reply_to_id
        self._cancel_reply()
        chat_id = self._chat_id
        thread_id = self._message_thread_id

        # Ensure every path exists and is readable (portal paths can expire or be FUSE-backed)
        usable_paths: list[str] = []
        for raw_path in paths:
            p = Path(raw_path)
            if not p.is_file():
                msg = f"Cannot send file: not found ({raw_path})"
                logger.error(msg)
                self._bus.publish_soon(SpeechAnnounceRequested(msg, True))
                wx.MessageBox(msg, "File not sent", wx.OK | wx.ICON_ERROR, self)
                return
            usable_paths.append(str(p))

        photo_exts = {".jpg", ".jpeg", ".png", ".webp"}
        video_exts = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
        audio_exts = {".mp3", ".ogg", ".flac", ".wav", ".m4a", ".opus"}

        if len(usable_paths) > 1:
            exts = {Path(p).suffix.lower() for p in usable_paths}
            if exts <= photo_exts:
                kind = "photo"
            elif exts <= video_exts:
                kind = "video"
            elif exts <= audio_exts:
                kind = "audio"
            else:
                kind = "document"
            coro = self._msg_svc.send_media_album(
                chat_id,
                usable_paths,
                kind,
                caption=caption,
                reply_to_message_id=reply_id,
                message_thread_id=thread_id,
            )
        else:
            path = usable_paths[0]
            ext = Path(path).suffix.lower()
            if ext in photo_exts:
                coro = self._msg_svc.send_photo(
                    chat_id,
                    path,
                    caption,
                    reply_to_message_id=reply_id,
                    message_thread_id=thread_id,
                )
            elif ext in video_exts:
                coro = self._msg_svc.send_video(
                    chat_id,
                    path,
                    caption,
                    reply_to_message_id=reply_id,
                    message_thread_id=thread_id,
                )
            elif ext in audio_exts:
                coro = self._msg_svc.send_audio(
                    chat_id,
                    path,
                    caption,
                    reply_to_message_id=reply_id,
                    message_thread_id=thread_id,
                )
            elif ext == ".gif":
                coro = self._msg_svc.send_animation(
                    chat_id,
                    file_path=path,
                    caption=caption,
                    reply_to_message_id=reply_id,
                    message_thread_id=thread_id,
                )
            else:
                coro = self._msg_svc.send_document(
                    chat_id,
                    path,
                    caption,
                    reply_to_message_id=reply_id,
                    message_thread_id=thread_id,
                )

        def _on_done(fut: Any) -> None:
            if not self or fut.cancelled():
                return
            exc = fut.exception()
            if exc is not None:
                logger.error("Failed to send file: %s", exc)
                self._bus.publish_soon(
                    SpeechAnnounceRequested(f"Failed to send file. {plain(exc)}", True)
                )
                wx.MessageBox(plain(exc), "File not sent", wx.OK | wx.ICON_ERROR, self)
            else:
                self._bus.publish_soon(SpeechAnnounceRequested("Sending file", False))

        future = self._run_async(coro)
        if future is not None and hasattr(future, "add_done_callback"):
            future.add_done_callback(lambda f: wx.CallAfter(_on_done, f))

    def _on_composer_more(self, _event: wx.CommandEvent) -> None:
        self._on_attach_file(_event)

    def _on_create_poll(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = CreatePollDialog(
            self,
            self._chat_id,
            self._msg_svc,
            self._run_async,
            message_thread_id=self._message_thread_id,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_open_stickers(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = StickerDialog(
            self,
            self._chat_id,
            self._msg_svc,
            self._run_async,
            self._reply_to_id,
            self._message_thread_id,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_open_gifs(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = GifDialog(
            self,
            self._chat_id,
            self._msg_svc,
            self._run_async,
            self._reply_to_id,
            self._message_thread_id,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_schedule_send(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        text = self._input_ctrl.GetValue().strip()
        if not text:
            wx.MessageBox("Type a message first to schedule or send silently.", "Schedule", wx.OK, self)
            return
        with ScheduleSendDialog(self) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self._on_send(None, **dlg.options)

    def _on_view_scheduled_queue(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = ScheduledQueueDialog(self, self._chat_id, self._msg_svc, self._run_async)
        dlg.ShowModal()
        dlg.Destroy()

    def _sync_send_voice_button(self, *, recording: bool | None = None) -> None:
        """Keep the single composer action button labelled Send or Voice Message."""
        is_recording = (
            getattr(self._audio_svc, "is_recording", False)
            if recording is None
            else recording
        )
        if is_recording:
            label = "Stop and Send Recording"
        elif self._input_ctrl.GetValue().strip():
            label = "Send"
        else:
            label = "Voice Message"
        if self._voice_msg_btn.GetLabel() != label:
            self._voice_msg_btn.SetLabel(label)
            self._voice_msg_btn.SetName(label)

    def _on_send_or_voice(self, event: wx.CommandEvent | None) -> None:
        if getattr(self._audio_svc, "is_recording", False):
            self._on_toggle_voice_record(event)
        elif self._input_ctrl.GetValue().strip():
            self._on_send(event)
        else:
            self._on_toggle_voice_record(event)

    def _set_recording_ui(self, active: bool) -> None:
        controls = (
            self._msg_label,
            self._input_ctrl,
            self._attach_btn,
        )
        for ctrl in controls:
            ctrl.Enable(not active)
            ctrl.Show(not active)
        if active:
            self._sync_send_voice_button(recording=True)
            self._voice_msg_btn.Enable(True)
            self.Layout()
            self._voice_msg_btn.SetFocus()
        else:
            self._sync_send_voice_button(recording=False)
            self._voice_msg_btn.Enable(True)
            self.Layout()
            if self._input_ctrl.IsShown():
                self._input_ctrl.SetFocus()

    def _cancel_voice_recording(self) -> None:
        if self._audio_svc.cancel_recording():
            self._set_recording_ui(False)
            if hasattr(self._audio_svc, "play_earcon"):
                self._audio_svc.play_earcon("record_discard")
            self._bus.publish_soon(SpeechAnnounceRequested("Recording cancelled", True))

    def _on_toggle_voice_record(self, _event: wx.Event | None) -> None:
        if self._chat_id is None:
            return
        if not self._audio_svc.is_recording:
            try:
                self._audio_svc.start_recording()
                self._recording_chat_id = self._chat_id
                self._recording_thread_id = self._message_thread_id
                self._recording_reply_id = self._reply_to_id
                self._set_recording_ui(True)
                self._run_async(
                    self._bus.publish(
                        SpeechAnnounceRequested(
                            "Recording voice message. Press Ctrl+R to stop and send, or Escape to cancel.",
                            True,
                        )
                    )
                )
            except Exception as err:
                self._recording_chat_id = None
                self._recording_thread_id = 0
                self._recording_reply_id = 0
                self._run_async(
                    self._bus.publish(SpeechAnnounceRequested(f"Microphone error. {plain(err)}", True))
                )
        else:
            chat_id = self._recording_chat_id if self._recording_chat_id is not None else self._chat_id
            thread_id = getattr(self, "_recording_thread_id", self._message_thread_id)
            reply_id = getattr(self, "_recording_reply_id", 0)
            self._recording_chat_id = None
            self._recording_thread_id = 0
            self._recording_reply_id = 0
            # Immediately restore composer UI and show optimistic voice message in list
            self._set_recording_ui(False)
            temp_id = (
                self._append_optimistic_message(
                    chat_id,
                    {
                        "@type": "messageVoiceNote",
                        "voice_note": {"duration": 0, "voice": {}},
                    },
                )
                if chat_id == self._chat_id
                else 0
            )
            self._run_async(
                self._finish_voice_recording(chat_id, temp_id, reply_id=reply_id, thread_id=thread_id)
            )

    async def _finish_voice_recording(
        self, chat_id: int, temp_id: int = 0, *, reply_id: int = 0, thread_id: int = 0
    ) -> None:
        try:
            path, duration = await self._audio_svc.stop_recording()
            message = await self._msg_svc.send_voice_note(
                chat_id,
                path,
                duration,
                reply_to_message_id=reply_id,
                message_thread_id=thread_id,
                topic_kind=getattr(self, "_topic_kind", "forum"),
            )
            wx.CallAfter(self._replace_optimistic, temp_id, message)
            await self._bus.publish(SpeechAnnounceRequested("Voice message sent", False))
        except Exception as err:
            wx.CallAfter(self._remove_optimistic_message, temp_id)
            await self._bus.publish(
                SpeechAnnounceRequested(f"Failed to send voice message. {plain(err)}", True)
            )
        finally:
            wx.CallAfter(self._reset_voice_button)

    def _reset_voice_button(self) -> None:
        if not self._audio_svc.is_recording:
            self._sync_send_voice_button()
            self._voice_msg_btn.Enable(True)

    def _open_bot_buttons(self) -> None:
        msg = self._msg_list.get_selected_message()
        if msg is None or self._chat_id is None:
            return
        if msg.get("reply_markup", {}).get("@type") != "replyMarkupInlineKeyboard":
            return

        def on_switch_inline(query: str) -> None:
            self._input_ctrl.SetValue(query)
            self._input_ctrl.SetInsertionPointEnd()
            self._input_ctrl.SetFocus()

        dlg = BotKeyboardDialog(
            self,
            self._chat_id,
            msg,
            self._bus,
            self._msg_svc,
            self._run_async,
            on_switch_inline=on_switch_inline,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_send(self, _event: wx.CommandEvent | None, *, when_online=False, **options) -> None:
        if self._chat_id is None:
            return
        raw_text = self._input_ctrl.GetValue()
        if not raw_text.strip():
            return
        accepted_cmd = getattr(self, "_accepted_command_prefix", "")
        self._accepted_command_prefix = ""
        text = raw_text.rstrip("\r\n")
        if accepted_cmd and text.startswith(accepted_cmd) and " — " in text:
            text = text.split(" — ", 1)[0].strip()
        if not text.strip():
            return
        reply_id = self._reply_to_id
        reply_quote = self._reply_quote
        thread_id = self._message_thread_id
        chat_id = self._chat_id
        pending_mentions = list(self._pending_mentions)
        self._pending_mentions.clear()
        self._hide_suggestions()
        self._cancel_reply()
        self._input_ctrl.Clear()
        self._sync_send_voice_button()
        temp_id = 0
        if not when_online and not options.get("schedule_date"):
            temp_id = self._append_optimistic_message(
                chat_id,
                {"@type": "messageText", "text": {"text": text, "entities": []}},
                reply_id=reply_id,
            )
        if self._active_action.startswith("Message not sent"):
            self._active_action = ""
            self._update_header()
        future = self._run_async(
            self._send_text_async(
                chat_id,
                text,
                reply_id,
                reply_quote,
                thread_id,
                when_online,
                pending_mentions=pending_mentions,
                **options,
            )
        )
        if future is not None:
            future.add_done_callback(
                lambda f: wx.CallAfter(
                    self._send_finished,
                    f,
                    chat_id,
                    thread_id,
                    text,
                    when_online,
                    temp_id,
                    reply_id,
                    reply_quote,
                    pending_mentions,
                )
            )

    def _refresh_failed_sends_bar(self) -> None:
        if not self or self.IsBeingDeleted() or not hasattr(self, "_failed_panel"):
            return
        key = (self._chat_id or 0, self._message_thread_id)
        items = self._failed_sends.get(key) or []
        if not items or self._chat_id is None:
            if self._failed_panel.IsShown():
                self._failed_panel.Hide()
                self.Layout()
            return
        first = items[0]
        snippet = str(first.get("text", "")).replace("\n", " ")[:60]
        count = len(items)
        reason = str(first.get("reason", "Send failed"))
        if count == 1:
            self._failed_label.SetLabel(f"Failed ({reason}): {snippet}")
        else:
            self._failed_label.SetLabel(f"{count} failed sends. Next ({reason}): {snippet}")
        if not self._failed_panel.IsShown():
            self._failed_panel.Show()
        self.Layout()

    def _enqueue_failed_send(
        self,
        cid: int,
        thread: int,
        text: str,
        reason: str,
        reply_id: int = 0,
        reply_quote: str = "",
        pending_mentions: list[tuple[Any, ...]] | None = None,
        when_online: bool = False,
        topic_kind: str = "forum",
    ) -> None:
        if not hasattr(self, "_failed_sends"):
            self._failed_sends = {}
        bucket = self._failed_sends.setdefault((cid, thread), [])
        bucket.append(
            {
                "text": text,
                "reason": reason,
                "reply_id": reply_id,
                "reply_quote": reply_quote,
                "pending_mentions": list(pending_mentions or ()),
                "when_online": when_online,
                "topic_kind": topic_kind,
            }
        )
        self._refresh_failed_sends_bar()

    def _on_retry_failed_send(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        key = (self._chat_id, self._message_thread_id)
        bucket = self._failed_sends.get(key) or []
        if not bucket:
            self._refresh_failed_sends_bar()
            return
        item = bucket.pop(0)
        if not bucket:
            self._failed_sends.pop(key, None)
        self._refresh_failed_sends_bar()
        cid, tid = key
        text = str(item["text"])
        reply_id = int(item.get("reply_id", 0) or 0)
        reply_quote = str(item.get("reply_quote", "") or "")
        mentions = list(item.get("pending_mentions") or ())
        when_online = bool(item.get("when_online", False))
        temp_id = (
            self._append_optimistic_message(
                cid,
                {"@type": "messageText", "text": {"text": text, "entities": []}},
                reply_id=reply_id,
            )
            if not when_online
            else 0
        )
        future = self._run_async(
            self._send_text_async(
                cid,
                text,
                reply_id,
                reply_quote,
                tid,
                when_online,
                pending_mentions=mentions,
            )
        )
        if future is not None:
            future.add_done_callback(
                lambda f: wx.CallAfter(
                    self._send_finished,
                    f,
                    cid,
                    tid,
                    text,
                    when_online,
                    temp_id,
                    reply_id,
                    reply_quote,
                    mentions,
                )
            )

    def _on_discard_failed_send(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        key = (self._chat_id, self._message_thread_id)
        bucket = self._failed_sends.get(key) or []
        if bucket:
            bucket.pop(0)
            if not bucket:
                self._failed_sends.pop(key, None)
        self._refresh_failed_sends_bar()
        self._bus.publish_soon(SpeechAnnounceRequested("Discarded failed message.", True))

    def _send_finished(
        self,
        future,
        cid,
        thread,
        text,
        online,
        temp_id=0,
        reply_id=0,
        reply_quote="",
        pending_mentions=None,
    ):
        if not self or self.IsBeingDeleted():
            return
        if future.cancelled():
            if cid == self._chat_id:
                self._remove_optimistic_message(temp_id)
            self._enqueue_failed_send(
                cid,
                thread,
                text,
                "Cancelled",
                reply_id=reply_id,
                reply_quote=reply_quote,
                pending_mentions=pending_mentions,
                when_online=online,
                topic_kind=getattr(self, "_topic_kind", "forum"),
            )
            self._show_send_error("Cancelled")
            return
        error = future.exception()
        if error:
            restore_text = getattr(error, "unsent_text", None) or text
            sent_some = getattr(error, "sent_count", 0) > 0
            reason = plain(error)
            if cid == self._chat_id:
                self._remove_optimistic_message(temp_id)
                if thread == self._message_thread_id and not self._input_ctrl.GetValue():
                    self._input_ctrl.SetValue(restore_text)
                    self._sync_send_voice_button()
                    if reply_id and not sent_some:
                        self._reply_to_id = reply_id
                        self._reply_quote = reply_quote
                        self._reply_banner.SetLabel(
                            f"Quoting: {reply_quote[:80]}" if reply_quote else "Replying to message"
                        )
                        self._reply_panel.Show()
                        self._msg_label.SetLabel("&Reply:")
                    if pending_mentions:
                        self._pending_mentions = list(pending_mentions)
                else:
                    # Keep the failed message queued without overwriting the user's new draft.
                    self._enqueue_failed_send(
                        cid,
                        thread,
                        restore_text,
                        reason,
                        reply_id=reply_id if not sent_some else 0,
                        reply_quote=reply_quote,
                        pending_mentions=pending_mentions,
                        when_online=online,
                        topic_kind=getattr(self, "_topic_kind", "forum"),
                    )
                self._show_send_error(error)
            else:
                self._enqueue_failed_send(
                    cid,
                    thread,
                    restore_text,
                    reason,
                    reply_id=reply_id if not sent_some else 0,
                    reply_quote=reply_quote,
                    pending_mentions=pending_mentions,
                    when_online=online,
                    topic_kind=getattr(self, "_topic_kind", "forum"),
                )
                self._bus.publish_soon(
                    SpeechAnnounceRequested(f"Message not sent in another chat. {reason}", True)
                )
            return
        if online:
            self._bus.publish_soon(SpeechAnnounceRequested("Scheduled for next online.", True))
            return
        self._replace_optimistic(temp_id, future.result())

    def _show_send_error(self, error: object) -> None:
        """Report a failed send in the header, never in a modal dialog.

        A modal box on a failed send took keyboard focus in the middle of
        typing and blocked the app until it was dismissed. The next send clears
        the line, and the typing indicator may replace it, exactly as the
        rate-limit notice already behaves.
        """
        reason = plain(error)
        self._active_action = f"Message not sent: {reason}"
        self._update_header()
        self._run_async(
            self._bus.publish(SpeechAnnounceRequested(f"Message not sent. {reason}", True))
        )

    async def _send_chunk_with_split_fallback(
        self,
        chat_id: int,
        chunk: str,
        *,
        reply_to_message_id: int,
        reply_quote_text: str,
        message_thread_id: int,
        when_online: bool,
        remaining_mentions: list[tuple[int, str]],
        **options,
    ) -> list[Any]:
        """Send one chunk, parsing entities safely and recursively splitting on MESSAGE_TOO_LONG."""
        send_text = chunk
        entities: list[dict[str, Any]] | None = None
        if any(tok in chunk for tok in ("**", "__", "`", "||", "~~", "[")):
            try:
                parsed = await self._msg_svc.parse_markdown_entities(chunk)
                if parsed.get("text"):
                    send_text = str(parsed["text"])
                    entities = list(parsed.get("entities", ()))
            except Exception as exc:
                raise RuntimeError(
                    f"Formatting could not be parsed ({plain(exc)}). Edit the message or remove formatting before sending."
                ) from exc
        if _msg_utf16_len(send_text) > SAFE_MESSAGE_UTF16_UNITS:
            sub_parts = split_telegram_message(chunk, max_units=max(256, SAFE_MESSAGE_UTF16_UNITS // 2))
            if len(sub_parts) > 1:
                results: list[Any] = []
                for sub_idx, sub in enumerate(sub_parts):
                    try:
                        results.extend(
                            await self._send_chunk_with_split_fallback(
                                chat_id,
                                sub,
                                reply_to_message_id=reply_to_message_id if sub_idx == 0 else 0,
                                reply_quote_text=reply_quote_text if sub_idx == 0 else "",
                                message_thread_id=message_thread_id,
                                when_online=when_online,
                                remaining_mentions=remaining_mentions,
                                **options,
                            )
                        )
                    except Exception as sub_exc:
                        sub_sent = len(results) + int(getattr(sub_exc, "sent_count", 0))
                        tail = getattr(sub_exc, "unsent_text", None) or sub
                        rest = [tail, *sub_parts[sub_idx + 1 :]]
                        if sub_sent > 0:
                            setattr(sub_exc, "sent_count", sub_sent)
                            setattr(sub_exc, "unsent_text", "\n\n".join(rest))
                        raise
                return results
        if remaining_mentions:
            chunk_mentions, leftover = partition_mentions_for_chunk(
                send_text, 0, remaining_mentions
            )
            legacy = [m for m in leftover if len(m) < 4]
            mention_entities = build_mention_entities(send_text, [*chunk_mentions, *legacy])
            if mention_entities:
                entities = merge_text_entities(entities, mention_entities)
                # Drop consumed exact-span mentions and only the first matching legacy entry.
                remaining_mentions[:] = [m for m in leftover if len(m) >= 4]
                if legacy:
                    # Keep unmatched legacy mentions for later chunks.
                    matched_legacy = build_mention_entities(send_text, legacy)
                    remaining_count = len(legacy) - len(matched_legacy)
                    if remaining_count > 0:
                        remaining_mentions.extend(legacy[-remaining_count:])
        try:
            res = await self._msg_svc.send_text(
                chat_id,
                send_text,
                reply_to_message_id=reply_to_message_id,
                reply_quote_text=reply_quote_text,
                message_thread_id=message_thread_id,
                topic_kind=getattr(self, "_topic_kind", "forum"),
                entities=entities,
                when_online=when_online,
                **options,
            )
            return [res]
        except Exception as exc:
            if "MESSAGE_TOO_LONG" in str(exc).upper() and _msg_utf16_len(chunk) > 256:
                half_limit = max(256, _msg_utf16_len(chunk) // 2)
                sub_parts = split_telegram_message(chunk, max_units=half_limit)
                if len(sub_parts) > 1:
                    results = []
                    for sub_idx, sub in enumerate(sub_parts):
                        try:
                            results.extend(
                                await self._send_chunk_with_split_fallback(
                                    chat_id,
                                    sub,
                                    reply_to_message_id=reply_to_message_id if sub_idx == 0 else 0,
                                    reply_quote_text=reply_quote_text if sub_idx == 0 else "",
                                    message_thread_id=message_thread_id,
                                    when_online=when_online,
                                    remaining_mentions=remaining_mentions,
                                    **options,
                                )
                            )
                        except Exception as sub_exc:
                            sub_sent = len(results) + int(getattr(sub_exc, "sent_count", 0))
                            tail = getattr(sub_exc, "unsent_text", None) or sub
                            rest = [tail, *sub_parts[sub_idx + 1 :]]
                            if sub_sent > 0:
                                setattr(sub_exc, "sent_count", sub_sent)
                                setattr(sub_exc, "unsent_text", "\n\n".join(rest))
                            raise
                    return results
            raise

    async def _send_text_async(
        self,
        chat_id: int,
        text: str,
        reply_id: int,
        reply_quote: str,
        thread_id: int,
        when_online: bool = False,
        *,
        pending_mentions: list[tuple[Any, ...]] | None = None,
        **options,
    ) -> Any:
        normalized = normalize_message_newlines(text)
        parts = split_telegram_message(normalized, max_units=SAFE_MESSAGE_UTF16_UNITS)
        if not parts:
            parts = [normalized]
        first_result: Any = None
        sent_count = 0
        remaining_mentions = list(pending_mentions or ())
        cursor = 0
        for idx, part in enumerate(parts):
            pos = normalized.find(part, cursor)
            if pos < 0:
                pos = cursor
            chunk_mentions, remaining_mentions = partition_mentions_for_chunk(
                part, pos, remaining_mentions
            )
            cursor = pos + len(part)
            try:
                results = await self._send_chunk_with_split_fallback(
                    chat_id,
                    part,
                    reply_to_message_id=reply_id if idx == 0 else 0,
                    reply_quote_text=reply_quote if idx == 0 else "",
                    message_thread_id=thread_id,
                    when_online=when_online,
                    remaining_mentions=chunk_mentions,
                    **options,
                )
            except Exception as exc:
                if sent_count > 0:
                    setattr(exc, "sent_count", sent_count)
                    setattr(exc, "unsent_text", "\n\n".join(parts[idx:]))
                raise
            if first_result is None and results:
                first_result = results[0]
            sent_count += len(results)
        return first_result

    def _on_open_profile(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        dlg = ProfileDialog(
            self,
            self._chat_id,
            self._bus,
            self._client,
            self._chat_svc,
            self._msg_svc,
            self._secret_svc,
            self._run_async,
            on_open_chat=self._on_open_chat,
            on_jump_to_message=lambda _cid, mid: self._jump_to_message_id(mid),
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_search_chat(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is None:
            return
        topic_id = self._message_thread_id
        if topic_id > 0:
            with wx.SingleChoiceDialog(
                self,
                "Choose where to search:",
                "Search Scope",
                ["This topic", "Entire group"],
            ) as scope_dlg:
                if scope_dlg.ShowModal() != wx.ID_OK:
                    return
                if scope_dlg.GetSelection() == 1:
                    topic_id = 0
        scope_label = "this topic" if topic_id > 0 else "this chat"
        query = wx.GetTextFromUser(
            f"Search messages in {scope_label}:", "Search Chat", "", self
        )
        if query:
            self._chat_search_seq = getattr(self, "_chat_search_seq", 0) + 1
            seq = self._chat_search_seq
            self._bus.publish_soon(
                SpeechAnnounceRequested(f"Searching {scope_label} for {query}.", False)
            )
            self._run_async(
                self._perform_search(
                    self._chat_id,
                    query,
                    seq=seq,
                    topic_id=topic_id,
                )
            )

    async def _perform_search(
        self,
        chat_id: int,
        query: str,
        *,
        seq: int = 0,
        topic_id: int = 0,
        from_message_id: int = 0,
    ) -> None:
        try:
            kwargs: dict[str, Any] = {"from_message_id": from_message_id}
            if topic_id > 0:
                kwargs["topic_id"] = topic_id
                kwargs["topic_kind"] = getattr(self, "_topic_kind", "forum")
            results = await self._msg_svc.search_chat_messages(chat_id, query, **kwargs)
            wx.CallAfter(
                self._show_search_results, chat_id, results, query, seq, topic_id
            )
        except Exception as exc:
            wx.CallAfter(self._show_search_error, chat_id, seq, plain(exc))

    def _show_search_error(self, cid: int, seq: int, message: str) -> None:
        if not self or cid != self._chat_id:
            return
        if seq and seq != getattr(self, "_chat_search_seq", 0):
            return
        self._active_action = f"Search failed: {message}"
        self._update_header()
        self._bus.publish_soon(SpeechAnnounceRequested(f"Search failed. {message}", True))

    def _show_search_results(
        self,
        cid: int,
        results: list[dict[str, Any]],
        query: str = "",
        seq: int = 0,
        topic_id: int = 0,
    ) -> None:
        if not self or cid != self._chat_id:
            return
        if seq and seq != getattr(self, "_chat_search_seq", 0):
            return
        if not results:
            self._active_action = "No matching messages found."
            self._update_header()
            self._bus.publish_soon(SpeechAnnounceRequested("No messages found.", True))
            return
        labels = [self._get_sender_name(m) + " — " + format_message_body(m) for m in results]
        has_more = len(results) >= 50
        if has_more:
            labels.append("Load older search results...")
        title = "Search results (this topic)" if topic_id > 0 else "Search results"
        with wx.SingleChoiceDialog(self, "Open a matching message", title, labels) as dlg:
            if dlg.ShowModal() == wx.ID_OK and cid == self._chat_id:
                sel = dlg.GetSelection()
                if has_more and sel == len(results):
                    oldest_id = int(results[-1].get("id", 0) or 0)
                    self._run_async(
                        self._perform_search(
                            cid,
                            query,
                            seq=seq,
                            topic_id=topic_id,
                            from_message_id=oldest_id,
                        )
                    )
                elif 0 <= sel < len(results):
                    self._jump_to_message_id(results[sel]["id"])

    def _on_jump_unread_mention(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is not None:
            self._run_async(
                self._jump_unread_filtered(
                    self._chat_id,
                    "searchMessagesFilterUnreadMention",
                    thread_id=self._message_thread_id,
                )
            )

    def _on_jump_unread_reaction(self, _event: wx.CommandEvent) -> None:
        if self._chat_id is not None:
            self._run_async(
                self._jump_unread_filtered(
                    self._chat_id,
                    "searchMessagesFilterUnreadReaction",
                    thread_id=self._message_thread_id,
                )
            )

    async def _jump_unread_filtered(
        self, chat_id: int, filter_type: str, *, thread_id: int = 0
    ) -> None:
        try:
            msgs = await self._msg_svc.search_chat_messages(
                chat_id, "", limit=1, filter_type=filter_type
            )
            if chat_id != self._chat_id or thread_id != self._message_thread_id:
                return
            if msgs:
                target_id = int(msgs[0].get("id", 0))
                if target_id > 0:
                    wx.CallAfter(self._jump_unread_if_current, chat_id, thread_id, target_id)
                    return
            # Never silently mark everything read when navigation returns no match.
            noun = "mentions" if filter_type == "searchMessagesFilterUnreadMention" else "reactions"
            await self._bus.publish(SpeechAnnounceRequested(f"No unread {noun} found.", True))
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Search error. {plain(err)}", True))

    def _jump_unread_if_current(self, chat_id: int, thread_id: int, target_id: int) -> None:
        if not self or self.IsBeingDeleted():
            return
        if chat_id != self._chat_id or thread_id != self._message_thread_id:
            return
        self._jump_to_message_id(target_id)

    def _start_call(self) -> None:
        if self._chat_id is None or not self._chat_svc.can_start_or_join_call(self._chat_id):
            return
        chat = self._client.chats.get(self._chat_id, {})
        ctype = chat.get("type", {})
        if self._on_start_call:
            self._on_start_call(self._chat_id, ctype.get("@type") == "chatTypePrivate", ctype)
