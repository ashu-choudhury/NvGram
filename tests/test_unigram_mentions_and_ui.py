"""Tests for Unigram-style @mention autocomplete, bottom jump bar, and tabbed ProfileDialog."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

wx = pytest.importorskip("wx")

from nvgram.core.event_bus import EventBus
from nvgram.core.events import SpeechAnnounceRequested
from nvgram.services.chat_service import ChatService
from nvgram.ui.chat_panel import (
    ConversationPanel,
    build_mention_entities,
    extract_command_token,
    extract_mention_token,
    merge_text_entities,
)
from nvgram.ui.group_manage_dialog import GroupManageDialog, PinnedMessagesDialog
from nvgram.ui.profile_dialog import ProfileDialog
from nvgram.ui.settings_dialog import SettingsDialog


def test_extract_mention_token() -> None:
    assert extract_mention_token("@", 1) == (0, 1, "")
    assert extract_mention_token("@ra", 3) == (0, 3, "ra")
    assert extract_mention_token("hello @al", 9) == (6, 9, "al")
    assert extract_mention_token("hi (@bob", 8) == (4, 8, "bob")
    assert extract_mention_token("email@example.com", 17) is None
    assert extract_mention_token("@bot query", 10) is None
    assert extract_mention_token("hello world", 11) is None


def test_extract_command_token() -> None:
    assert extract_command_token("/", 1) == (0, 1, "")
    assert extract_command_token("/he", 3) == (0, 3, "he")
    assert extract_command_token("/help arg", 9) is None
    assert extract_command_token("say /help", 9) is None


def test_build_mention_entities_utf16_offsets() -> None:
    # Emoji occupies 2 UTF-16 code units, so "Rahul" starts at UTF-16 offset 3.
    text = "👋 Rahul hello"
    entities = build_mention_entities(text, [(42, "Rahul")])
    assert entities == [
        {
            "@type": "textEntity",
            "offset": 3,
            "length": 5,
            "type": {"@type": "textEntityTypeMentionName", "user_id": 42},
        }
    ]
    merged = merge_text_entities(
        [{"@type": "textEntity", "offset": 9, "length": 5, "type": {"@type": "textEntityTypeBold"}}],
        entities,
    )
    assert [e["offset"] for e in merged or []] == [3, 9]


@pytest.mark.asyncio
async def test_chat_service_search_mention_candidates() -> None:
    gateway = AsyncMock()
    gateway.request.return_value = {
        "members": [
            {"member_id": {"@type": "messageSenderUser", "user_id": 1}},
            {"member_id": {"@type": "messageSenderUser", "user_id": 2}},
            {"member_id": {"@type": "messageSenderUser", "user_id": 3}},
            {"member_id": {"@type": "messageSenderUser", "user_id": 99}},
        ]
    }
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1001: {
                "id": -1001,
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 1001},
            }
        },
        users={
            1: {
                "id": 1,
                "first_name": "Alice",
                "last_name": "Smith",
                "usernames": {"editable_username": "alice"},
            },
            2: {
                "id": 2,
                "first_name": "Rahul",
                "last_name": "",
                "usernames": {},
            },
            3: {
                "id": 3,
                "first_name": "Deleted",
                "type": {"@type": "userTypeDeleted"},
            },
            99: {
                "id": 99,
                "first_name": "Me",
                "usernames": {"editable_username": "me"},
            },
        },
    )
    svc = ChatService(gateway, EventBus(), client)  # type: ignore[arg-type]
    cands = await svc.search_mention_candidates(-1001, "", limit=20)
    assert [c["user_id"] for c in cands] == [1, 2]
    assert cands[0]["insert_text"] == "@alice "
    assert cands[0]["needs_entity"] is False
    assert cands[1]["insert_text"] == "Rahul "
    assert cands[1]["needs_entity"] is True

    req = gateway.request.await_args.args[0]
    assert req["@type"] == "getSupergroupMembers"
    assert req["filter"]["@type"] == "supergroupMembersFilterMention"


def _make_panel_and_frame():
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    spoken: list[str] = []
    bus.publish_soon = lambda e: spoken.append(e.text) if isinstance(e, SpeechAnnounceRequested) else None  # type: ignore[method-assign]
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1005: {
                "id": -1005,
                "title": "Dev Team",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 5},
                "unread_mention_count": 2,
                "unread_reaction_count": 1,
                "permissions": {"can_send_basic_messages": True},
            }
        },
        supergroups={
            5: {
                "id": 5,
                "is_channel": False,
                "is_forum": False,
                "member_count": 42,
                "status": {"@type": "chatMemberStatusMember"},
            }
        },
        basic_groups={},
        online_counts={-1005: 5},
        users={
            10: {
                "id": 10,
                "first_name": "Alice",
                "usernames": {"editable_username": "alice"},
            },
            20: {
                "id": 20,
                "first_name": "Rahul",
                "usernames": {},
            },
        },
    )
    noop = SimpleNamespace(
        playing_message_id=None,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
        send_chat_action=lambda *_a, **_kw: None,
        set_chat_draft=lambda *_a, **_kw: None,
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
    return app, frame, panel, spoken


def test_jump_bar_and_mention_autocomplete_keyboard_flow() -> None:
    _app, frame, panel, spoken = _make_panel_and_frame()
    try:
        panel.open_chat(-1005)
        # Jump buttons live inside the bottom navigation bar, below the message list.
        assert panel._mentions_btn.GetParent() is panel._jump_bar
        assert panel._reactions_btn.GetParent() is panel._jump_bar
        assert panel._latest_btn.GetParent() is panel._jump_bar
        assert panel._latest_btn.GetLabel() == "Latest"
        assert panel._jump_bar.IsShown() is True
        assert panel._cancel_reply_btn.GetParent() is panel._reply_panel

        # Seed message senders so typing '@' immediately populates suggestions.
        panel._msg_list.set_messages(
            [
                {"id": 1, "sender_id": {"@type": "messageSenderUser", "user_id": 10}},
                {"id": 2, "sender_id": {"@type": "messageSenderUser", "user_id": 20}},
            ]
        )

        # Simulate typing '@' in the composer (most recent sender Rahul is first)
        panel._input_ctrl.SetValue("@")
        panel._input_ctrl.SetInsertionPoint(1)
        panel._update_inline_suggestions("@", 1)
        assert panel._suggestions_list.IsShown() is True
        assert panel._suggestions_list.GetCount() == 2
        assert panel._suggestions_list.GetSelection() == wx.NOT_FOUND

        # Down arrow selects the first suggestion (Rahul) and announces it
        down_ev = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        down_ev.SetKeyCode(wx.WXK_DOWN)
        panel._on_input_key(down_ev)
        assert panel._suggestions_list.GetSelection() == 0
        assert any("Rahul" in s for s in spoken)

        # Move to Alice (has username) and insert with Enter
        down_ev2 = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        down_ev2.SetKeyCode(wx.WXK_DOWN)
        panel._on_input_key(down_ev2)
        assert panel._suggestions_list.GetSelection() == 1

        enter_ev = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        enter_ev.SetKeyCode(wx.WXK_RETURN)
        panel._on_input_key(enter_ev)
        assert panel._suggestions_list.IsShown() is False
        assert panel._input_ctrl.GetValue() == "@alice "
        assert panel._pending_mentions == []

        # Now type '@' again, choose Rahul (no username), ensure entity tracking
        panel._input_ctrl.SetValue("@alice @")
        panel._input_ctrl.SetInsertionPoint(8)
        panel._update_inline_suggestions("@alice @", 8)
        panel._move_suggestion_selection(1)
        assert panel._accept_suggestion() is True
        assert panel._input_ctrl.GetValue() == "@alice Rahul "
        assert panel._pending_mentions == [(20, "Rahul")]

        # Escape dismisses suggestions without clearing pending reply
        panel._reply_to_id = 55
        panel._input_ctrl.SetValue("hi @")
        panel._input_ctrl.SetInsertionPoint(4)
        panel._update_inline_suggestions("hi @", 4)
        assert panel._suggestions_list.IsShown() is True
        esc_ev = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        esc_ev.SetKeyCode(wx.WXK_ESCAPE)
        panel._on_input_key(esc_ev)
        assert panel._suggestions_list.IsShown() is False
        assert panel._reply_to_id == 55
    finally:
        if panel._mention_timer and panel._mention_timer.IsRunning():
            panel._mention_timer.Stop()
        frame.Destroy()


def test_command_suggestions_show_inline() -> None:
    _app, frame, panel, _spoken = _make_panel_and_frame()
    try:
        panel.open_chat(-1005)
        panel._bot_commands = [("help", "Show help"), ("start", "Start bot")]
        panel._input_ctrl.SetValue("/h")
        panel._input_ctrl.SetInsertionPoint(2)
        panel._update_inline_suggestions("/h", 2)
        assert panel._suggestions_list.IsShown() is True
        assert panel._suggestions_list.GetCount() == 1
        assert "/help" in panel._suggestions_list.GetString(0)
        panel._move_suggestion_selection(1)
        assert panel._accept_suggestion() is True
        assert panel._input_ctrl.GetValue() == "/help "
    finally:
        frame.Destroy()


def test_profile_dialog_uses_structured_info_tab_not_readonly_edit() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1009: {
                "id": -1009,
                "title": "Accessibility Hub",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
                "notification_settings": {"mute_for": 0},
            }
        },
        supergroups={
            9: {
                "id": 9,
                "is_channel": False,
                "member_count": 120,
                "usernames": {"editable_username": "a11yhub"},
                "status": {"@type": "chatMemberStatusMember"},
            }
        },
        basic_groups={},
        online_counts={-1009: 14},
        users={},
    )
    noop = SimpleNamespace()
    dlg = ProfileDialog(
        frame,
        -1009,
        bus,
        client,  # type: ignore[arg-type]
        noop,  # type: ignore[arg-type]
        noop,  # type: ignore[arg-type]
        noop,  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        assert not hasattr(dlg, "_info_text")
        assert dlg._header_title.GetLabel() == "Accessibility Hub"
        assert "120 members" in dlg._header_subtitle.GetLabel()
        assert dlg._mute_btn.GetLabel() == "Mute Notifications"

        # Ensure no read-only multiline TextCtrl is used in the Info tab
        info_page = dlg._notebook.GetPage(0)
        readonly_texts = [
            c
            for c in info_page.GetChildren()
            if isinstance(c, wx.TextCtrl) and (c.GetWindowStyleFlag() & wx.TE_READONLY)
        ]
        assert readonly_texts == []

        dlg._apply_group_info(
            {
                "description": "Screen reader friendly Telegram group.",
                "member_count": 125,
                "invite_link": {"invite_link": "https://t.me/+xyz123"},
            }
        )
        keys = dict(dlg._info_rows)
        assert keys["Username"] == "@a11yhub"
        assert keys["Description"] == "Screen reader friendly Telegram group."
        assert keys["Invite Link"] == "https://t.me/+xyz123"
        assert keys["Members"] == "125"
        assert dlg._notebook.GetPageText(dlg._members_tab_idx) == "Members (125)"
        # Regular members must not see the Edit group button.
        assert dlg._edit_btn.IsShown() is False
    finally:
        dlg.Destroy()
        frame.Destroy()


def test_header_order_pinned_bar_and_next_reaction() -> None:
    _app, frame, panel, _spoken = _make_panel_and_frame()
    try:
        panel.open_chat(-1005)
        root = panel.GetSizer()
        header_sizer = root.GetItem(0).GetSizer()
        order = [item.GetWindow() for item in header_sizer.GetChildren()]
        assert order == [
            panel._back_btn,
            panel._profile_btn,
            panel._voice_call_btn,
            panel._search_btn,
            panel._more_btn,
        ]
        assert panel._more_btn.GetLabel() == "More Options"
        assert panel._pinned_btn.GetParent() is panel._pinned_bar
        assert panel._pinned_btn.GetLabel() == "Pinned Messages"
        assert panel._manage_btn.IsShown() is False
        assert "Next Reaction" in panel._reactions_btn.GetLabel()
        assert panel._reactions_btn.GetParent() is panel._jump_bar
        panel._apply_pinned_preview(
            -1005,
            [
                {
                    "id": 9,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 10},
                    "content": {"@type": "messageText", "text": {"text": "Welcome!"}},
                }
            ],
        )
        assert "Pinned:" in panel._pinned_btn.GetLabel()
        assert "Welcome!" in panel._pinned_btn.GetLabel()
    finally:
        frame.Destroy()


@pytest.mark.asyncio
async def test_chat_service_get_all_pinned_messages_paginates() -> None:
    gateway = AsyncMock()
    gateway.request.side_effect = [
        {"messages": [{"id": i} for i in range(100, 50, -1)]},
        {"messages": [{"id": 50}, {"id": 49}]},
    ]
    client = SimpleNamespace(chats={}, users={})
    svc = ChatService(gateway, EventBus(), client)  # type: ignore[arg-type]
    pinned = await svc.get_all_pinned_messages(-1001)
    assert len(pinned) == 52
    assert gateway.request.await_count == 2
    assert gateway.request.await_args_list[1].args[0]["from_message_id"] == 51


def test_group_manage_pinned_and_settings_dialogs() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1009: {
                "id": -1009,
                "title": "Dev Group",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
                "permissions": {"can_send_basic_messages": True, "can_pin_messages": False},
                "message_auto_delete_time": 86400,
            }
        },
        supergroups={
            9: {
                "id": 9,
                "is_channel": False,
                "is_forum": True,
                "usernames": {"editable_username": "devgroup"},
            }
        },
        users={10: {"id": 10, "first_name": "Alice"}},
    )
    noop = SimpleNamespace()
    gdlg = GroupManageDialog(
        frame,
        -1009,
        client,  # type: ignore[arg-type]
        noop,  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        tabs = [gdlg._notebook.GetPageText(i) for i in range(gdlg._notebook.GetPageCount())]
        assert tabs == ["Info", "Invite Links", "Permissions", "Actions"]
        gdlg._apply_loaded_info(
            {
                "description": "Welcome to Dev Group",
                "invite_link": {"invite_link": "https://t.me/+primary"},
                "slow_mode_delay": 30,
                "is_all_history_available": False,
            }
        )
        assert gdlg._desc.GetValue() == "Welcome to Dev Group"
        assert gdlg._primary_link_lbl.GetLabel() == "https://t.me/+primary"
        assert gdlg._forum_cb.GetValue() is True
        assert gdlg._history_choice.GetSelection() == 1
        assert gdlg._perm_cbs["can_send_basic_messages"].GetValue() is True
        assert gdlg._perm_cbs["can_pin_messages"].GetValue() is False

        gdlg._apply_invite_links(
            [
                {"invite_link": "https://t.me/+primary", "is_primary": True},
                {
                    "invite_link": "https://t.me/+extra1",
                    "name": "Guests",
                    "member_count": 3,
                    "member_limit": 10,
                    "creates_join_request": True,
                },
            ]
        )
        assert gdlg._links_list.GetCount() == 1
        assert "Guests" in gdlg._links_list.GetString(0)
        assert "[Approval]" in gdlg._links_list.GetString(0)
    finally:
        gdlg.Destroy()

    pdlg = PinnedMessagesDialog(
        frame, -1009, noop, lambda c: c.close() if hasattr(c, "close") else None, client=client  # type: ignore[arg-type]
    )
    try:
        pdlg._apply(
            [
                {
                    "id": 1,
                    "date": 1700000000,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 10},
                    "content": {"@type": "messageText", "text": {"text": "Rule 1"}},
                },
                {
                    "id": 2,
                    "date": 1700000100,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 10},
                    "content": {"@type": "messageText", "text": {"text": "Rule 2"}},
                },
            ]
        )
        assert pdlg.GetTitle() == "Pinned Messages (2)"
        assert pdlg._list.GetCount() == 2
        assert "Alice" in pdlg._list.GetString(0)
    finally:
        pdlg.Destroy()

    prefs = SimpleNamespace(
        speech_enabled=True,
        earcons_enabled=True,
        announce_incoming_messages=True,
        announce_typing=False,
        ctrl_enter=True,
    )
    settings_svc = SimpleNamespace(prefs=prefs, save_prefs=lambda: None)
    sdlg = SettingsDialog(
        frame,
        settings_svc,  # type: ignore[arg-type]
        noop,  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        assert sdlg._ctrl_enter_cb.GetValue() is True
    finally:
        sdlg.Destroy()
        frame.Destroy()
