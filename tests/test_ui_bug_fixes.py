"""Regression tests for CRITICAL and HIGH UI bug fixes found in the audit."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

wx = pytest.importorskip("wx")

from nvgram.core.event_bus import EventBus
from nvgram.core.events import FileDownloadProgress
from nvgram.ui.chat_panel import ConversationPanel
from nvgram.ui.group_manage_dialog import GroupManageDialog
from nvgram.ui.main_frame import MainFrame
from nvgram.ui.poll_dialog import CreatePollDialog, ViewPollDialog
from nvgram.ui.profile_dialog import ProfileDialog, _MediaTabPanel
from nvgram.ui.settings_dialog import SettingsDialog
from nvgram.ui.topics_panel import TopicsDialog


def test_play_adjacent_media_uses_select_row_and_handles_video_note() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=1,
        chats={1: {"id": 1, "title": "Chat", "type": {"@type": "chatTypePrivate", "user_id": 2}}},
        supergroups={},
        basic_groups={},
        online_counts={},
        users={2: {"id": 2, "first_name": "Bob"}},
    )
    noop = SimpleNamespace(
        playing_message_id=None,
        loaded_message_id=1,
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
    try:
        panel.open_chat(1)
        panel._msg_list.set_messages(
            [
                {
                    "id": 1,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 2},
                    "content": {
                        "@type": "messageVoiceNote",
                        "voice_note": {"duration": 3, "voice": {"id": 10}},
                    },
                },
                {
                    "id": 2,
                    "sender_id": {"@type": "messageSenderUser", "user_id": 2},
                    "content": {
                        "@type": "messageVideoNote",
                        "video_note": {"duration": 5, "video": {"id": 20}},
                    },
                },
            ]
        )
        assert panel.play_adjacent_media(1) is True
        assert panel._msg_list.get_selected_index() == 1
    finally:
        frame.Destroy()


def test_settings_blocked_and_proxy_indices_stay_in_sync() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    prefs = SimpleNamespace(
        speech_enabled=True,
        earcons_enabled=True,
        announce_incoming_messages=True,
        announce_typing=False,
        ctrl_enter=False,
    )
    unblocked: list[int] = []
    removed: list[int] = []
    proxies_store: list[dict] = [
        {"id": 1, "server": "a", "port": 1080, "is_enabled": True},
        {"id": 2, "server": "b", "port": 1081, "is_enabled": False},
    ]

    async def _remove_proxy(pid: int) -> None:
        removed.append(pid)
        proxies_store[:] = [p for p in proxies_store if p["id"] != pid]

    async def _get_proxies() -> list[dict]:
        return list(proxies_store)

    async def _block_user(uid: int, block: bool = False) -> None:
        unblocked.append(uid)

    pending: list = []
    chat_svc = SimpleNamespace(
        _client=SimpleNamespace(users={10: {"first_name": "Alice", "last_name": "K"}}),
        block_user=_block_user,
    )
    settings_svc = SimpleNamespace(
        prefs=prefs,
        save_prefs=lambda: None,
        remove_proxy=_remove_proxy,
        get_proxies=_get_proxies,
    )
    dlg = SettingsDialog(
        frame,
        settings_svc,  # type: ignore[arg-type]
        chat_svc,  # type: ignore[arg-type]
        lambda c: pending.append(c) if hasattr(c, "close") else None,
    )
    try:
        assert dlg._blocked_list.GetName() == "Blocked Users"
        # Include a non-user blocked entry first; indices must still align!
        dlg._apply_blocked(
            [
                {"sender_id": {"@type": "messageSenderChat", "chat_id": -1001}},
                {"sender_id": {"@type": "messageSenderUser", "user_id": 10}},
                {"sender_id": {"@type": "messageSenderUser", "user_id": 20}},
            ]
        )
        assert dlg._blocked_list.GetCount() == 2
        import asyncio

        with patch("nvgram.ui.settings_dialog.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
            dlg._blocked_list.SetSelection(0)
            pending.clear()
            dlg._on_unblock_selected(None)  # type: ignore[arg-type]
            asyncio.run(pending[0])
            assert unblocked == [10]
            assert len(dlg._blocked) == 1
            dlg._blocked_list.SetSelection(0)
            pending.clear()
            dlg._on_unblock_selected(None)  # type: ignore[arg-type]
            asyncio.run(pending[0])
            assert unblocked == [10, 20]

        # Proxy removal keeps self._proxies in sync and updating proxies preserves cache label.
        dlg._apply_storage_proxies({"size": 10 * 1024 * 1024}, [
            {"id": 1, "server": "a", "port": 1080, "is_enabled": True},
            {"id": 2, "server": "b", "port": 1081, "is_enabled": False},
        ])
        assert "10.0 MB" in dlg._storage_lbl.GetLabel()
        dlg._apply_proxies([
            {"id": 1, "server": "a", "port": 1080, "is_enabled": True},
            {"id": 2, "server": "b", "port": 1081, "is_enabled": False},
        ])
        assert "10.0 MB" in dlg._storage_lbl.GetLabel()
        with patch("nvgram.ui.settings_dialog.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
            dlg._proxy_list.SetSelection(0)
            pending.clear()
            dlg._on_remove_proxy(None)  # type: ignore[arg-type]
            asyncio.run(pending[0])
            assert removed == [1]
            assert dlg._proxy_list.GetCount() == 1
            dlg._proxy_list.SetSelection(0)
            pending.clear()
            dlg._on_remove_proxy(None)  # type: ignore[arg-type]
            asyncio.run(pending[0])
            assert removed == [1, 2]
            assert dlg._proxy_list.GetCount() == 0
    finally:
        for coro in pending:
            if hasattr(coro, "close"):
                coro.close()
        dlg.Destroy()
        frame.Destroy()


def test_view_poll_dialog_enforces_single_choice() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    msg = {
        "id": 5,
        "content": {
            "@type": "messagePoll",
            "poll": {
                "question": {"text": "Favorite?"},
                "total_voter_count": 0,
                "is_closed": False,
                "type": {"@type": "pollTypeRegular", "allow_multiple_answers": False},
                "options": [
                    {"text": {"text": "A"}, "voter_count": 0, "vote_percentage": 0},
                    {"text": {"text": "B"}, "voter_count": 0, "vote_percentage": 0},
                ],
            },
        },
    }
    dlg = ViewPollDialog(frame, 1, msg, SimpleNamespace(), lambda c: None)  # type: ignore[arg-type]
    try:
        assert dlg.GetEscapeId() == wx.ID_CLOSE
        dlg._list.Check(0, True)
        ev = wx.CommandEvent(wx.wxEVT_CHECKLISTBOX)
        ev.SetInt(0)
        dlg._on_check_option(ev)
        dlg._list.Check(1, True)
        ev2 = wx.CommandEvent(wx.wxEVT_CHECKLISTBOX)
        ev2.SetInt(1)
        dlg._on_check_option(ev2)
        assert dlg._list.IsChecked(0) is False
        assert dlg._list.IsChecked(1) is True
    finally:
        dlg.Destroy()
        frame.Destroy()


def test_create_poll_on_send_done_handles_destroyed_dialog() -> None:
    fake_future = SimpleNamespace(cancelled=lambda: False, exception=lambda: RuntimeError("boom"))
    with patch.object(wx, "MessageBox") as mock_box:
        CreatePollDialog._on_send_done(fake_future, None)
        mock_box.assert_called_once()


def test_profile_dialog_cleans_up_media_subscriptions_on_destroy() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1009: {
                "id": -1009,
                "title": "Test Group",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
                "notification_settings": {"mute_for": 0},
            }
        },
        supergroups={9: {"id": 9, "is_channel": False, "member_count": 2, "status": {"@type": "chatMemberStatusCreator"}}},
        basic_groups={},
        online_counts={},
        users={1: {"id": 1, "first_name": "Alice", "last_name": "Wonder"}},
    )
    dlg = ProfileDialog(
        frame,
        -1009,
        bus,
        client,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    labels, _uids, _st = dlg._format_members(
        [{"member_id": {"@type": "messageSenderUser", "user_id": 1}, "status": {}}]
    )
    assert "Alice Wonder" in labels[0]
    dlg.Destroy()
    # EventBus delivery after Destroy must not raise.
    import asyncio
    asyncio.run(bus.publish(FileDownloadProgress(1, 0, 10, True, False, "")))
    frame.Destroy()


@pytest.mark.asyncio
async def test_main_frame_search_call_users_handles_dicts() -> None:
    pending: list = []
    frame = SimpleNamespace(
        _chat_svc=SimpleNamespace(
            search_contacts=AsyncMock(return_value=[{"id": 10, "first_name": "Alice", "last_name": "B"}]),
            search_public_chats=AsyncMock(
                return_value=[{"id": 20, "title": "Bob", "type": {"@type": "chatTypePrivate", "user_id": 20}}]
            ),
        ),
        _client=SimpleNamespace(users={20: {"first_name": "Bob", "usernames": {"active_usernames": ["bob"]}}}),
        _run_async=lambda coro: pending.append(coro),
    )
    captured: list[tuple[int, str]] = []
    fake_dlg = SimpleNamespace(
        _search_seq=1,
        apply_remote_results=lambda found, seq: captured.extend(found),
    )
    with patch("nvgram.ui.main_frame.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
        MainFrame._search_call_users(frame, fake_dlg, "ab")  # type: ignore[arg-type]
        await pending[0]
    assert (10, "Alice B") in captured
    assert (20, "Bob (@bob)") in captured


def test_media_tab_links_enables_jump_to_message() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    jumped: list[tuple[int, int]] = []
    tab = _MediaTabPanel(
        frame,
        "Links",
        "searchMessagesFilterUrl",
        42,
        bus,
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
        on_jump_to_message=lambda cid, mid: jumped.append((cid, mid)),
    )
    try:
        tab._apply_batch(
            [{"id": 777, "content": {"@type": "messageText", "text": {"text": "https://example.com"}}}],
            True,
        )
        tab._list.Select(tab._list.model.GetItem(0))
        tab._update_action_button()
        assert tab._action_btn.GetLabel() == "Jump to Message"
        assert tab._action_btn.IsEnabled() is True
        assert tab._jump_btn is not None and tab._jump_btn.IsEnabled() is True
        tab._on_primary_action()
        assert jumped == [(42, 777)]
    finally:
        tab.cleanup()
        frame.Destroy()


def test_inline_results_and_send_error_restore() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=1,
        chats={1: {"id": 1, "title": "Chat", "type": {"@type": "chatTypePrivate", "user_id": 2}}},
        supergroups={},
        basic_groups={},
        online_counts={},
        users={2: {"id": 2, "first_name": "Bob"}},
    )
    noop = SimpleNamespace(
        playing_message_id=None,
        loaded_message_id=1,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
        send_chat_action=lambda *_a, **_kw: None,
        set_chat_draft=lambda *_a, **_kw: None,
        send_text=lambda *_a, **_kw: None,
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
        panel.open_chat(1)
        panel._pinned_btn.SetLabel("Pinned: Welcome")
        panel._inline_seq = 5
        panel._apply_inline_results(5, 99, [{"id": "r1", "title": "Result 1"}])
        assert panel._suggestion_mode == "inline"
        assert panel._suggestions_list.GetCount() == 1
        assert panel._suggestions_list.IsShown() is True

        panel._input_ctrl.SetValue("hi @Bob")
        panel._pending_mentions = [(2, "Bob")]
        panel._reply_to_id = 55
        panel._reply_quote = "orig"
        panel._on_send(None)
        assert panel._pinned_btn.GetLabel() == "Pinned: Welcome"

        failed = SimpleNamespace(cancelled=lambda: False, exception=lambda: RuntimeError("net"))
        with patch.object(panel, "_show_send_error"):
            panel._send_finished(failed, 1, 0, "hi @Bob", False, 0, 55, "orig", [(2, "Bob")])
        assert panel._input_ctrl.GetValue() == "hi @Bob"
        assert panel._reply_to_id == 55
        assert panel._pending_mentions == [(2, "Bob")]
    finally:
        frame.Destroy()


def test_create_poll_quiz_controls_and_thread_id() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    dlg = CreatePollDialog(
        frame,
        10,
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
        message_thread_id=321,
    )
    try:
        assert dlg._message_thread_id == 321
        assert dlg._correct_spin.IsEnabled() is False
        assert dlg._multi_cb.IsEnabled() is True
        dlg._quiz_cb.SetValue(True)
        dlg._sync_quiz_controls(None)
        assert dlg._correct_spin.IsEnabled() is True
        assert dlg._multi_cb.IsEnabled() is False
        assert dlg._multi_cb.GetValue() is False
    finally:
        dlg.Destroy()
        frame.Destroy()


def test_topics_dialog_has_pin_button() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    dlg = TopicsDialog(
        frame,
        -1001,
        "Forum",
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
        lambda _tid, _name: None,
    )
    try:
        labels = [child.GetLabel() for child in dlg.GetChildren() if isinstance(child, wx.Button)]
        assert any("Pin" in lbl for lbl in labels)
    finally:
        dlg.Destroy()
        frame.Destroy()


@pytest.mark.asyncio
async def test_group_manage_diff_only_save_and_member_gating() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    client = SimpleNamespace(
        chats={
            -1002: {
                "id": -1002,
                "title": "Old Title",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 2},
                "message_auto_delete_time": 0,
                "permissions": {},
            }
        },
        supergroups={
            2: {
                "id": 2,
                "is_channel": False,
                "is_forum": False,
                "status": {"@type": "chatMemberStatusMember"},
            }
        },
        basic_groups={},
    )
    set_title = AsyncMock()
    set_desc = AsyncMock()
    chat_svc = SimpleNamespace(set_chat_title=set_title, set_chat_description=set_desc)
    dlg = GroupManageDialog(
        frame,
        -1002,
        client,  # type: ignore[arg-type]
        chat_svc,  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        assert dlg._title.IsEnabled() is False
        assert dlg._can_invite_users is False
        with patch("nvgram.ui.group_manage_dialog.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
            await dlg._save_async("Old Title", "", "", 0, 0, True, False)
        set_title.assert_not_awaited()
        set_desc.assert_not_awaited()
        with patch("nvgram.ui.group_manage_dialog.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
            await dlg._save_async("New Title", "", "", 0, 0, True, False)
        set_title.assert_awaited_once_with(-1002, "New Title")
        set_desc.assert_not_awaited()
    finally:
        dlg.Destroy()
        frame.Destroy()


def test_settings_extra_prefs_and_block_current_session_terminate() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    prefs = SimpleNamespace(
        speech_enabled=True,
        earcons_enabled=True,
        announce_incoming_messages=True,
        announce_typing=False,
        ctrl_enter=False,
        private_previews=True,
        run_in_background=False,
        check_updates=True,
    )
    saved = False

    def _save() -> None:
        nonlocal saved
        saved = True

    settings_svc = SimpleNamespace(prefs=prefs, save_prefs=_save)
    dlg = SettingsDialog(
        frame,
        settings_svc,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        assert dlg._private_previews_cb.GetValue() is True
        assert dlg._run_bg_cb.GetValue() is False
        assert dlg._updates_cb.GetValue() is True
        dlg._private_previews_cb.SetValue(False)
        dlg._run_bg_cb.SetValue(True)
        dlg._updates_cb.SetValue(False)
        with patch.object(dlg, "EndModal"):
            dlg._on_save(None)  # type: ignore[arg-type]
        assert saved is True
        assert prefs.private_previews is False
        assert prefs.run_in_background is True
        assert prefs.check_updates is False

        dlg._apply_sessions([{"id": 1, "device_model": "Laptop", "is_current": True}])
        dlg._sess_list.SetSelection(0)
        with patch("nvgram.ui.settings_dialog.wx.MessageBox") as mock_box:
            dlg._on_term_selected(None)  # type: ignore[arg-type]
            mock_box.assert_called_once()
    finally:
        dlg.Destroy()
        frame.Destroy()


def test_settings_category_navigation_keyboard_flow() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    prefs = SimpleNamespace(
        speech_enabled=True,
        earcons_enabled=True,
        announce_incoming_messages=True,
        announce_typing=False,
        ctrl_enter=False,
        private_previews=False,
        run_in_background=True,
        check_updates=False,
    )
    settings_svc = SimpleNamespace(prefs=prefs, save_prefs=lambda: None)
    dlg = SettingsDialog(
        frame,
        settings_svc,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        names = [dlg._category_list.GetString(i) for i in range(dlg._category_list.GetCount())]
        assert names[0] == "Accessibility"
        assert "My Profile" in names
        assert "Privacy and Security" in names
        assert "Notifications and Sounds" in names
        assert "Data and Storage" in names
        assert "Devices (Active Sessions)" in names
        assert "Help & Support" in names
        assert dlg._category_heading.GetLabel() == "Accessibility"

        # Switching category hides previous panel and shows selected panel.
        prof_idx = names.index("My Profile")
        dlg._category_list.SetSelection(prof_idx)
        dlg._on_category_changed(None)  # type: ignore[arg-type]
        assert dlg._category_heading.GetLabel() == "My Profile"
        assert dlg._categories[0][1].IsShown() is False
        assert dlg._categories[prof_idx][1].IsShown() is True

        # Press Enter on a category moves focus into its first control.
        dlg._open_selected_category()
        assert dlg._fn_ctrl.GetName() == "First Name"
    finally:
        dlg.Destroy()
        frame.Destroy()


@pytest.mark.asyncio
async def test_long_message_recursive_split_and_partial_restore() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=1,
        chats={1: {"id": 1, "title": "Chat", "type": {"@type": "chatTypePrivate", "user_id": 2}}},
        supergroups={},
        basic_groups={},
        online_counts={},
        users={2: {"id": 2, "first_name": "Bob"}},
    )
    sent: list[str] = []
    calls = 0

    async def _send_text(_cid: int, text: str, **_kw):
        nonlocal calls
        calls += 1
        # Simulate TDLib rejecting a single chunk > 1500 chars with MESSAGE_TOO_LONG.
        if len(text) > 1500:
            raise RuntimeError("MESSAGE_TOO_LONG")
        sent.append(text)
        return {"id": calls}

    noop = SimpleNamespace(
        playing_message_id=None,
        loaded_message_id=1,
        can_start_or_join_call=lambda _cid: False,
        mark_all_as_read=lambda *_a, **_kw: None,
        send_chat_action=lambda *_a, **_kw: None,
        set_chat_draft=lambda *_a, **_kw: None,
        send_text=_send_text,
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
        panel.open_chat(1)
        long_text = ("word " * 500).strip()
        await panel._send_text_async(1, long_text, 0, "", 0)
        assert len(sent) >= 2
        assert all(len(s) <= 1500 for s in sent)
        assert " ".join(sent).replace("  ", " ") == long_text

        # Partial failure restores only unsent text.
        err = RuntimeError("network")
        setattr(err, "sent_count", 1)
        setattr(err, "unsent_text", "part two only")
        failed = SimpleNamespace(cancelled=lambda: False, exception=lambda: err)
        with patch.object(panel, "_show_send_error"):
            panel._send_finished(failed, 1, 0, "part one\n\npart two only", False, 0, 55, "q", [])
        assert panel._input_ctrl.GetValue() == "part two only"
        assert panel._reply_to_id == 0
    finally:
        frame.Destroy()


def test_no_readonly_textctrls_and_profile_copy_moved_to_info_tab() -> None:
    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1009: {
                "id": -1009,
                "title": "Dev Group",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
                "notification_settings": {"mute_for": 0},
                "permissions": {},
            }
        },
        supergroups={
            9: {
                "id": 9,
                "is_channel": False,
                "is_forum": False,
                "member_count": 5,
                "status": {"@type": "chatMemberStatusCreator"},
            }
        },
        basic_groups={},
        online_counts={},
        users={},
    )
    prof = ProfileDialog(
        frame,
        -1009,
        bus,
        client,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    gm = GroupManageDialog(
        frame,
        -1009,
        client,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    try:
        assert prof._copy_info_btn.GetParent() is prof._notebook.GetPage(0)
        assert prof._more_btn.GetLabel() == "&More Options"
        assert isinstance(gm._primary_link_lbl, wx.StaticText)
        assert gm._slow_mode_choice is not None
        assert gm._slow_mode_choice.GetParent() is gm._notebook.GetPage(2)
    finally:
        gm.Destroy()
        prof.Destroy()
        frame.Destroy()


def test_invite_link_and_username_context_menus_and_header_no_layout_thrash() -> None:
    from nvgram.ui.menu_utils import extract_invite_link

    assert extract_invite_link("Join https://t.me/+AbC_123 now") == "https://t.me/+AbC_123"
    assert extract_invite_link("t.me/joinchat/XYZ-9") == "t.me/joinchat/XYZ-9"
    assert extract_invite_link("tg://join?invite=TOK123") == "tg://join?invite=TOK123"
    assert extract_invite_link("https://example.com/@alice") == ""

    app = wx.App.Get() or wx.App(False)  # noqa: F841
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        my_user_id=99,
        chats={
            -1009: {
                "id": -1009,
                "title": "Dev Group",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 9},
                "notification_settings": {"mute_for": 0},
                "permissions": {},
            }
        },
        supergroups={
            9: {
                "id": 9,
                "is_channel": False,
                "is_forum": False,
                "member_count": 5,
                "usernames": {"editable_username": "devgroup"},
                "status": {"@type": "chatMemberStatusCreator"},
            }
        },
        basic_groups={},
        online_counts={},
        users={},
    )
    prof = ProfileDialog(
        frame,
        -1009,
        bus,
        client,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        lambda c: c.close() if hasattr(c, "close") else None,
    )
    noop = SimpleNamespace(
        playing_message_id=None,
        loaded_message_id=1,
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
    try:
        # ProfileDialog Info tab exact context menu labels for Invite Link and Username.
        prof._apply_group_info({"invite_link": {"invite_link": "https://t.me/+secretlink"}})
        captured_menus: list[list[str]] = []

        def _capture_popup(_owner, menu, **_kw):
            captured_menus.append([i.GetItemLabel() for i in menu.GetMenuItems()])
            menu.Destroy()

        with patch("nvgram.ui.profile_dialog.popup_menu_at", side_effect=_capture_popup):
            keys = [k for k, _v in prof._info_rows]
            prof._info_list.Select(prof._info_list.model.GetItem(keys.index("Invite Link")))
            prof._on_info_context_menu(None)
            prof._info_list.Select(prof._info_list.model.GetItem(keys.index("Username")))
            prof._on_info_context_menu(None)
        assert captured_menus[0] == ["&Copy Invite Link"]
        assert captured_menus[1] == ["&Copy"]

        # Message context menu includes Copy Invite Link when message contains one.
        panel.open_chat(-1009)
        msg_menu = panel._build_message_menu(
            {"id": 1, "content": {"@type": "messageText", "text": {"text": "https://t.me/+abc"}}}
        )
        try:
            labels = [i.GetItemLabel() for i in msg_menu.GetMenuItems()]
            assert "Copy &Invite Link" in labels
        finally:
            msg_menu.Destroy()

        # Repeated _update_header() with unchanged state must not trigger Layout() thrashing.
        panel._update_header()
        with patch.object(panel, "Layout") as mock_layout:
            panel._update_header()
            mock_layout.assert_not_called()
    finally:
        prof.Destroy()
        frame.Destroy()
