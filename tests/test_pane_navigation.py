from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("wx")

from nvgram.services.message_service import MessageService, SEARCH_TYPES
from nvgram.ui.chat_panel import _VirtualMessageList
from nvgram.ui.main_frame import _ChatRow


def test_keyboard_navigation_keeps_single_selection():
    view = Mock()
    view._model.messages = [{}, {}]
    view._model.GetItem.return_value = 1
    view.GetCurrentItem.return_value = 0
    view.get_selected_index.return_value = 1
    _VirtualMessageList.select_row(view, 1)
    view.SetCurrentItem.assert_called_once_with(1)
    view.UnselectAll.assert_not_called()
    view.Select.assert_not_called()
    view.GetCurrentItem.return_value = 1
    _VirtualMessageList.select_row(view, 1)
    view.SetCurrentItem.assert_called_once()


def test_results_have_distinct_keys():
    assert _ChatRow("search_message", 1, "a", message_id=3).key != _ChatRow(
        "search_message", 1, "a", message_id=4
    ).key


@pytest.mark.asyncio
@pytest.mark.parametrize("category", SEARCH_TYPES)
async def test_search_category(category):
    gateway = AsyncMock()
    gateway.request.return_value = {"messages": [{"id": 3}]}
    result = await MessageService(gateway).search_messages_global("notes", category=category)
    request = gateway.request.await_args.args[0]
    assert request["filter"]["@type"] == "searchMessagesFilter" + SEARCH_TYPES[category]
    assert result == [{"id": 3}]


def test_receipts_only_refresh_changed_outgoing_rows():
    from nvgram.ui.chat_panel import ConversationPanel

    panel = Mock()
    panel._chat_id = 1
    panel._read_outbox = 10
    panel._client.chats = {1: {"last_read_outbox_message_id": 12}}
    model = panel._msg_list._model
    model.messages = [
        {"id": 10, "is_outgoing": True},
        {"id": 11},
        {"id": 12, "is_outgoing": True},
        {"id": 13, "is_outgoing": True},
    ]
    for _ in range(2):
        ConversationPanel._on_chat_updated(panel, Mock(chat_id=1))
    model.RowChanged.assert_called_once_with(2)
    model._text_cache.pop.assert_called_once_with(12, None)


def test_escape_in_chat_list_preserves_pending_reply(monkeypatch):
    import wx
    from nvgram.ui.main_frame import MainFrame

    frame = Mock()
    frame._search_ctrl.GetValue.return_value = ""
    frame._chats_panel.IsDescendant.return_value = True
    monkeypatch.setattr(wx, "Window", Mock())
    event = Mock()
    event.GetKeyCode.return_value = wx.WXK_ESCAPE
    MainFrame._on_char_hook(frame, event)
    event.Skip.assert_called_once()
    frame._conv_panel._cancel_reply.assert_not_called()
    frame._show_chat_list.assert_not_called()


def test_clear_search_refreshes_once_and_invalidates_pending_results():
    from nvgram.ui.main_frame import MainFrame

    frame = Mock()
    frame._search_seq = 3
    frame._search_ctrl.GetValue.return_value = ""
    frame._on_search_text = MainFrame._on_search_text.__get__(frame)
    MainFrame._clear_search(frame)
    frame._search_timer.Stop.assert_called_once()
    frame._refresh_chats.assert_called_once()
    frame.SetStatusText.assert_called_once_with("")
    assert frame._search_seq == 4


def test_reopening_active_chat_preserves_reply_and_selection():
    from nvgram.ui.chat_panel import ConversationPanel

    panel = Mock(_chat_id=7, _message_thread_id=0, _reply_to_id=42)
    panel._join_panel_btn.IsShownOnScreen.return_value = False
    panel._join_panel.IsShown.return_value = False
    panel._input_ctrl.IsShownOnScreen.return_value = True
    panel._input_ctrl.IsShown.return_value = True
    panel._input_ctrl.IsEnabled.return_value = True
    # A Mock panel has no bound methods of its own, so bind the real one.
    panel._focus_open_target = lambda: ConversationPanel._focus_open_target(panel)
    ConversationPanel.open_chat(panel, 7)
    panel._input_ctrl.SetFocus.assert_called_once()
    panel._msg_list.set_messages.assert_not_called()
    panel._selected_ids.clear.assert_not_called()
    panel._run_async.assert_not_called()
    assert panel._reply_to_id == 42


@pytest.mark.parametrize("direction,index", [("UP", 4), ("DOWN", 0)])
def test_search_arrow_navigation(direction, index):
    import wx
    from nvgram.ui.main_frame import MainFrame

    frame = Mock()
    frame._chat_list._model.GetCount.return_value = 5
    event = Mock()
    event.GetModifiers.return_value = 0
    event.GetKeyCode.return_value = getattr(wx, "WXK_" + direction)
    MainFrame._on_search_key(frame, event)
    frame._chat_list.select_row.assert_called_once_with(index)
    frame._chat_list.SetFocus.assert_called_once()


def test_folder_switch_clears_active_search():
    from nvgram.ui.main_frame import MainFrame

    frame = Mock()
    frame._search_ctrl.GetValue.return_value = "notes"
    frame._chat_list._model.GetCount.return_value = 0
    MainFrame._switch_chat_list(frame, "chatListMain")
    frame._clear_search.assert_called_once()
    frame._refresh_chats.assert_not_called()


@pytest.mark.asyncio
async def test_search_page_preserves_opaque_offset_and_filter():
    gateway = AsyncMock()
    gateway.request.return_value = {"messages": [{"id": 7}], "next_offset": "next/=="}
    page = await MessageService(gateway).search_messages_page("report", category="Files", offset="a+b=")
    request = gateway.request.await_args.args[0]
    assert request["offset"] == "a+b="
    assert request["filter"]["@type"] == "searchMessagesFilterDocument"
    assert page == ([{"id": 7}], "next/==")


def test_pagination_retry_and_duplicate_results():
    from nvgram.ui.main_frame import MainFrame

    existing = _ChatRow("search_message", 1, "first", message_id=4)
    other = _ChatRow("search_message", 2, "second", message_id=4)
    frame = Mock(_search_seq=3, _search_rows=[existing], _search_offset="a")
    frame._search_ctrl.GetValue.return_value = "notes"
    MainFrame._apply_search_rows(frame, 3, "notes", [], True, "a", "a")
    frame._chat_list.set_rows.assert_not_called()
    assert frame._search_offset == "a"
    assert not frame._search_busy
    MainFrame._apply_search_rows(frame, 3, "notes", [existing, other], False, "a", "a")
    frame._chat_list.set_rows.assert_called_once_with([existing, other])
    assert frame._search_offset == ""


def test_stale_page_cannot_replace_new_search():
    from nvgram.ui.main_frame import MainFrame

    frame = Mock(_search_seq=4, _search_busy=True)
    MainFrame._apply_search_rows(frame, 3, "notes", [], False, "old", "next")
    frame._chat_list.set_rows.assert_not_called()
    assert frame._search_busy


@pytest.mark.asyncio
async def test_private_search_page_skips_previews_and_contact_lookup(monkeypatch):
    from nvgram.ui import main_frame

    frame = Mock()
    frame._settings_svc.prefs.private_previews = True
    frame._client.chats = {4: {"title": "School"}}
    frame._msg_svc.search_messages_page = AsyncMock(return_value=([{"chat_id": 4, "id": 9}], ""))
    callback = Mock()
    monkeypatch.setattr(main_frame.wx, "CallAfter", callback)
    formatter = Mock()
    monkeypatch.setattr(main_frame, "format_chat_last_message", formatter)
    await main_frame.MainFrame._perform_live_search(frame, "exam", 2, "All results", "token")
    frame._search_people_and_chats.assert_not_called()
    formatter.assert_not_called()
    assert callback.call_args.args[3][0].label == "Message in School"


def test_load_more_blocks_overlapping_requests():
    from nvgram.ui.main_frame import MainFrame

    frame = Mock(_search_timer=None, _search_busy=True, _search_offset="next")
    frame._search_ctrl.GetValue.return_value = " notes "
    MainFrame._load_more_results(frame)
    frame._trigger_live_search.assert_not_called()
    frame._search_busy = False
    MainFrame._load_more_results(frame)
    frame._trigger_live_search.assert_called_once_with("notes", "next")


@pytest.mark.asyncio
@pytest.mark.parametrize("count,marked", [(0, False), (0, True), (3, False), (3, True)])
async def test_chat_read_shortcut(monkeypatch, count, marked):
    import wx
    from nvgram.ui.main_frame import MainFrame

    frame = Mock()
    frame._selected_chat_id.return_value = 7
    frame._toggle_chat_read = MainFrame._toggle_chat_read.__get__(frame)
    frame._client.chats = {7: {"unread_count": count, "is_marked_as_unread": marked,
                               "last_message": {"id": 99}}}
    frame._chat_svc = AsyncMock()
    monkeypatch.setattr(wx, "CallAfter", lambda callback, status: callback(status))
    event = Mock()
    event.GetKeyCode.return_value = ord("U")
    event.GetModifiers.return_value = wx.MOD_CONTROL | wx.MOD_SHIFT
    MainFrame._on_chat_list_key(frame, event)
    await frame._run_async.call_args.args[0]
    if count:
        frame._chat_svc.mark_all_as_read.assert_awaited_once_with(7, [99])
    else:
        frame._chat_svc.mark_all_as_read.assert_not_awaited()
    if marked or not count:
        frame._chat_svc.toggle_chat_marked_as_unread.assert_awaited_once_with(7, not marked)
    else:
        frame._chat_svc.toggle_chat_marked_as_unread.assert_not_awaited()
    frame.integrated.report.assert_called_once_with(
        "Marked as read." if count or marked else "Marked as unread."
    )


@pytest.mark.asyncio
async def test_pin_uses_active_folder_only():
    from nvgram.services.chat_service import ChatService
    from nvgram.ui.main_frame import MainFrame

    frame = Mock(_current_list="chatListFolder", _current_folder_id=8)
    frame._selected_chat_id.return_value = 7
    frame._client.chats = {7: {"positions": [
        {"list": {"@type": "chatListFolder", "chat_folder_id": 5}, "is_pinned": True}
    ]}}
    gateway = AsyncMock()
    frame._chat_svc = ChatService(gateway, Mock(), frame._client)
    MainFrame._toggle_selected_pin(frame)
    await frame._run_async.call_args.args[0]
    request = gateway.request.await_args.args[0]
    assert request["chat_list"] == {"@type": "chatListFolder", "chat_folder_id": 8}
    assert request["is_pinned"] is True


def test_favorite_targets_highlighted_chat_in_split_view(monkeypatch):
    import wx
    from nvgram.ui.integrated import Integrated

    monkeypatch.setattr(wx, "Window", Mock())
    commands = Mock(cid=4, account="user")
    commands.frame._chats_panel.IsDescendant.return_value = True
    commands.frame._selected_chat_id.return_value = 7
    commands.prefs.favorites = {}
    Integrated.favorite(commands)
    commands.account_save.assert_called_once_with("favorites", [7])
