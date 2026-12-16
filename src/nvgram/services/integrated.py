"""Pure helpers for Integrated chat and message navigation."""

from datetime import datetime


def draft_text(draft):
    if not isinstance(draft, dict):
        return ""
    content = draft.get("content") or draft.get("input_message_text") or {}
    return (content.get("text") or {}).get("text") or ""


def next_unread(chats, current):
    ids = [c["id"] for c in chats if c.get("unread_count") or c.get("is_marked_as_unread")]
    if current in ids:
        ids = ids[ids.index(current) + 1 :] + ids[: ids.index(current)]
    return ids[0] if ids else None


def draft_stats(text):
    return f"{len(text)} characters, {len(text.split())} words, {text.count(chr(10)) + 1 if text else 0} lines"


def message_date(msg):
    return (
        datetime.fromtimestamp(msg["date"]).strftime("%Y-%m-%d %H:%M")
        if msg.get("date")
        else "Unknown date"
    )


def search_rows(rows, query):
    words = query.casefold().split()
    return [i for i, row in enumerate(rows) if all(word in row.casefold() for word in words)]
