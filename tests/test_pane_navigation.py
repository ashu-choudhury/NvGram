from unittest.mock import AsyncMock, Mock

import pytest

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
