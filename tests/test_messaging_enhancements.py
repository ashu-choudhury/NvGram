from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import wx

from nvgram.core.event_bus import EventBus
from nvgram.services.message_service import MessageService
from nvgram.ui.chat_panel import ConversationPanel, extract_message_interactive_items
from nvgram.ui.forward_dialog import ForwardDialog
from nvgram.ui.gif_dialog import GifDialog


class _CaptureGateway:
    def __init__(self, response: dict[str, Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response = response or {}

    async def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        return self._response


@pytest.mark.asyncio
async def test_send_media_album_and_quote_reply(tmp_path: Path) -> None:
    p1 = tmp_path / "a.jpg"
    p2 = tmp_path / "b.jpg"
    p1.write_bytes(b"img1")
    p2.write_bytes(b"img2")

    gw = _CaptureGateway({"@type": "messages"})
    svc = MessageService(gw)  # type: ignore[arg-type]

    await svc.send_media_album(100, [str(p1), str(p2)], "photo", caption="Trip")
    album_call = gw.calls[-1]
    assert album_call["@type"] == "sendMessageAlbum"
    assert len(album_call["input_message_contents"]) == 2
    assert album_call["input_message_contents"][0]["caption"]["text"] == "Trip"
    assert album_call["input_message_contents"][1]["caption"]["text"] == ""

    await svc.send_text(100, "Agreed", reply_to_message_id=50, reply_quote_text="exact quote")
    quote_call = gw.calls[-1]
    assert quote_call["reply_to"]["quote"]["@type"] == "inputTextQuote"
    assert quote_call["reply_to"]["quote"]["text"]["text"] == "exact quote"


@pytest.mark.asyncio
async def test_mentions_reactions_and_animations_service() -> None:
    gw = _CaptureGateway({"animations": [{"file_name": "cat.mp4", "animation": {"id": 99}}]})
    svc = MessageService(gw)  # type: ignore[arg-type]

    await svc.read_all_chat_mentions(100)
    assert gw.calls[-1] == {"@type": "readAllChatMentions", "chat_id": 100}

    await svc.read_all_chat_reactions(100)
    assert gw.calls[-1] == {"@type": "readAllChatReactions", "chat_id": 100}

    anims = await svc.get_saved_animations()
    assert len(anims) == 1
    assert anims[0]["file_name"] == "cat.mp4"

    await svc.send_animation(100, file_id=99)
    assert gw.calls[-1]["input_message_content"]["@type"] == "inputMessageAnimation"
    assert gw.calls[-1]["input_message_content"]["animation"]["id"] == 99


def test_smart_mention_and_hashtag_extraction() -> None:
    msg = {
        "id": 1,
        "content": {
            "@type": "messageText",
            "text": {
                "text": "Ping @durov about #nvgram",
                "entities": [
                    {"offset": 5, "length": 6, "type": {"@type": "textEntityTypeMention"}},
                    {"offset": 18, "length": 7, "type": {"@type": "textEntityTypeHashtag"}},
                ],
            },
        },
    }
    items = extract_message_interactive_items(msg)
    kinds = {it["kind"]: it["value"] for it in items}
    assert kinds["open_mention"] == "durov"
    assert kinds["search_tag"] == "#nvgram"


def test_readonly_slowmode_and_unread_badges_in_chat_panel() -> None:
    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        users={},
        chats={
            -100900: {
                "id": -100900,
                "title": "News Channel",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 900},
                "unread_mention_count": 3,
                "unread_reaction_count": 2,
                "permissions": {"can_send_basic_messages": True},
            }
        },
        supergroups={
            900: {
                "id": 900,
                "is_channel": True,
                "is_forum": False,
                "status": {"@type": "chatMemberStatusMember"},
            }
        },
        basic_groups={},
        online_counts={},
    )
    noop = SimpleNamespace(
        playing_message_id=None,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
    )
    panel = ConversationPanel(
        frame,
        bus=bus,
        client=client,  # type: ignore[arg-type]
        chat_svc=noop,  # type: ignore[arg-type]
        msg_svc=noop,  # type: ignore[arg-type]
        secret_svc=noop,  # type: ignore[arg-type]
        call_svc=noop,  # type: ignore[arg-type]
        audio_svc=noop,  # type: ignore[arg-type]
        run_async=lambda c: c.close() if hasattr(c, "close") else None,
        on_back=lambda: None,
    )
    try:
        panel.open_chat(-100900)
        assert panel._input_ctrl.IsEnabled() is False
        assert "read-only" in panel._input_ctrl.GetHint().lower()
        assert panel._mentions_btn.IsShown() is True
        assert "3" in panel._mentions_btn.GetLabel()
        assert panel._reactions_btn.IsShown() is True
        assert "2" in panel._reactions_btn.GetLabel()

        # Test formatting helper
        panel._input_ctrl.SetValue("hello world")
        panel._input_ctrl.SetSelection(0, 5)
        panel._wrap_input_selection("**", "**")
        assert panel._input_ctrl.GetValue() == "**hello** world"
    finally:
        frame.Destroy()


def test_forward_dialog_options_and_gif_dialog() -> None:
    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    client = SimpleNamespace(get_sorted_chats=lambda _l: [])
    chat_svc = SimpleNamespace(get_contacts=lambda: [])
    fdlg = ForwardDialog(frame, 1, client, chat_svc, lambda c: c.close())  # type: ignore[arg-type]
    try:
        fdlg._send_copy_cb.SetValue(True)
        fdlg._remove_caption_cb.SetValue(True)
        assert fdlg.get_options() == (True, True)
    finally:
        fdlg.Destroy()

    sent_calls: list[Any] = []
    msg_svc = SimpleNamespace(
        get_saved_animations=lambda: None,
        send_animation=lambda cid, **kw: sent_calls.append((cid, kw)),
    )
    gdlg = GifDialog(frame, 100, msg_svc, lambda c: c.close() if hasattr(c, "close") else None)  # type: ignore[arg-type]
    try:
        gdlg._populate([{"file_name": "wave.mp4", "width": 320, "height": 240, "duration": 2, "animation": {"id": 55}}])
        assert gdlg._list.GetCount() == 1
        gdlg._send_selected()
        assert sent_calls == [(100, {"file_id": 55, "reply_to_message_id": 0, "message_thread_id": 0})]
    finally:
        gdlg.Destroy()
        frame.Destroy()


@pytest.mark.asyncio
async def test_same_chat_jump_fetches_uncached_target_message(monkeypatch: pytest.MonkeyPatch) -> None:
    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        users={},
        chats={200: {"id": 200, "title": "Channel 2", "type": {"@type": "chatTypeSupergroup", "supergroup_id": 2}}},
        supergroups={2: {"id": 2, "is_channel": True, "status": {"@type": "chatMemberStatusCreator"}}},
        basic_groups={},
        online_counts={},
    )
    history_calls = 0

    async def _open_chat(_cid: int) -> None:
        pass

    async def _get_history(_cid: int, *, from_message_id: int = 0, offset: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        nonlocal history_calls
        history_calls += 1
        # Simulate TDLib missing target_id=500 on first call before get_message warms cache
        if history_calls == 1:
            return [{"id": 499, "content": {"@type": "messageText", "text": {"text": "prev"}}}]
        return [
            {"id": 500, "content": {"@type": "messageText", "text": {"text": "target 500"}}},
            {"id": 499, "content": {"@type": "messageText", "text": {"text": "prev"}}},
        ]

    async def _get_message(_cid: int, mid: int) -> dict[str, Any]:
        return {"id": mid, "content": {"@type": "messageText", "text": {"text": "target 500"}}}

    chat_svc = SimpleNamespace(
        open_chat=_open_chat,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
    )
    msg_svc = SimpleNamespace(get_chat_history=_get_history, get_message=_get_message)
    noop = SimpleNamespace(playing_message_id=None)

    captured: list[tuple[int, list[dict[str, Any]], int | None, bool]] = []
    monkeypatch.setattr(
        wx,
        "CallAfter",
        lambda fn, *a, **kw: captured.append((a[0], a[1], a[2], a[3])) if fn.__name__ == "_apply_initial_messages" else None,
    )

    panel = ConversationPanel(
        frame,
        bus=bus,
        client=client,  # type: ignore[arg-type]
        chat_svc=chat_svc,  # type: ignore[arg-type]
        msg_svc=msg_svc,  # type: ignore[arg-type]
        secret_svc=noop,  # type: ignore[arg-type]
        call_svc=noop,  # type: ignore[arg-type]
        audio_svc=noop,  # type: ignore[arg-type]
        run_async=lambda c: c.close() if hasattr(c, "close") else None,
        on_back=lambda: None,
    )
    try:
        panel._chat_id = 200
        await panel._load_chat(200, target_message_id=500)
        assert len(captured) == 1
        cid, ordered, select_idx, focus_list = captured[0]
        assert cid == 200
        assert focus_list is True
        assert select_idx is not None
        assert ordered[select_idx]["id"] == 500
    finally:
        frame.Destroy()
