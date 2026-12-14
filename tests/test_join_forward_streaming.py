from __future__ import annotations

import asyncio
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import FileDownloadProgress
from nvgram.media.audio_service import AudioService
from nvgram.services.link_service import LinkService
from nvgram.services.message_service import MessageService
from nvgram.ui.chat_panel import ConversationPanel
from nvgram.ui.forward_dialog import ForwardDialog


def test_unjoined_group_hides_messages_and_shows_join_panel() -> None:
    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    bus = EventBus()
    client = SimpleNamespace(
        users={},
        chats={
            -100555: {
                "id": -100555,
                "title": "Python Group",
                "type": {"@type": "chatTypeSupergroup", "supergroup_id": 555},
            }
        },
        supergroups={
            555: {
                "id": 555,
                "is_channel": False,
                "is_forum": False,
                "member_count": 10,
                "status": {"@type": "chatMemberStatusLeft"},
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
        run_async=lambda _coro: None,
        on_back=lambda: None,
    )
    try:
        panel.open_chat(-100555)
        assert panel._join_panel.IsShown() is True
        assert panel._join_btn.IsShown() is True
        assert panel._msg_list.IsShown() is False
        assert panel._input_ctrl.IsShown() is False

        # Simulate joining: status changes to member
        client.supergroups[555]["status"] = {"@type": "chatMemberStatusMember"}
        panel._finish_join_onboarding(-100555)
        assert panel._join_panel.IsShown() is False
        assert panel._join_btn.IsShown() is False
        assert panel._msg_list.IsShown() is True
        assert panel._input_ctrl.IsShown() is True
    finally:
        frame.Destroy()


@pytest.mark.asyncio
async def test_invite_link_returns_preview_when_not_member() -> None:
    bus = EventBus()
    client = SimpleNamespace(chats={})

    async def _check_invite(_link: str) -> dict[str, Any]:
        return {
            "chat_id": 0,
            "title": "Secret Devs",
            "member_count": 42,
            "type": {"@type": "inviteLinkChatTypeSupergroup"},
        }

    chat_svc = SimpleNamespace(check_invite_link=_check_invite)
    svc = LinkService(gateway=None, bus=bus, client=client, chat_svc=chat_svc)  # type: ignore[arg-type]
    res = await svc.resolve("https://t.me/+InviteHash")
    assert res.action == "invite_preview"
    assert res.chat_title == "Secret Devs"
    assert res.member_count == 42
    assert res.is_channel is False


@pytest.mark.asyncio
async def test_message_service_get_message_link() -> None:
    calls: list[dict[str, Any]] = []

    class _GW:
        async def request(self, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(payload)
            return {"link": "https://t.me/channel/99"}

    svc = MessageService(_GW())  # type: ignore[arg-type]
    link = await svc.get_message_link(-100123, 99 << 20)
    assert link == "https://t.me/channel/99"
    assert calls[0]["@type"] == "getMessageLink"


def test_forward_dialog_multi_select_and_filter() -> None:
    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    client = SimpleNamespace(
        get_sorted_chats=lambda _list: [
            {"id": 1, "title": "Alice", "type": {"@type": "chatTypePrivate", "user_id": 11}},
            {"id": 2, "title": "Dev Group", "type": {"@type": "chatTypeBasicGroup"}},
        ]
    )
    chat_svc = SimpleNamespace(get_contacts=lambda: [])
    dlg = ForwardDialog(frame, 1, client, chat_svc, lambda c: c.close())  # type: ignore[arg-type]
    try:
        # Check Alice (index 0) and Dev Group (index 1)
        dlg._list.Check(0, True)
        dlg._checked_keys.add(dlg._visible_targets[0].key)
        dlg._list.Check(1, True)
        dlg._checked_keys.add(dlg._visible_targets[1].key)

        # Filter to "Dev" -> Alice hidden, Dev Group still checked
        dlg._filter_ctrl.SetValue("Dev")
        dlg._rebuild_list()
        assert dlg._list.GetCount() == 1
        assert dlg._list.IsChecked(0) is True

        targets = dlg.get_selected_targets()
        assert [t.chat_id for t in targets] == [1, 2]
    finally:
        dlg.Destroy()
        frame.Destroy()


@pytest.mark.asyncio
async def test_progressive_streaming_playback_starts_before_download_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create a small valid WAV file that grows on disk
    media_path = tmp_path / "voice.wav"
    with wave.open(str(media_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x01\x00" * 12000)

    class _DummyStream:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr("nvgram.media.audio_service.sd.RawOutputStream", lambda **_kw: _DummyStream())

    bus = EventBus()
    audio = AudioService(bus=bus, earcons_enabled=False)
    try:
        # Emit initial progress with is_downloading_completed=False
        await bus.publish(
            FileDownloadProgress(
                file_id=77,
                local_path=str(media_path),
                downloaded_size=10000,
                expected_size=24044,
                is_downloading_active=True,
                is_downloading_completed=False,
            )
        )

        # Complete download slightly later in background
        async def _finish_later() -> None:
            await asyncio.sleep(0.05)
            await bus.publish(
                FileDownloadProgress(
                    file_id=77,
                    local_path=str(media_path),
                    downloaded_size=24044,
                    expected_size=24044,
                    is_downloading_active=False,
                    is_downloading_completed=True,
                )
            )

        task = asyncio.create_task(_finish_later())
        state = await audio.toggle_streaming_playback(
            message_id=999,
            file_id=77,
            initial_path=str(media_path),
            is_completed=False,
        )
        assert state == "playing"
        assert audio.playing_message_id == 999
        await task
    finally:
        audio.close()
