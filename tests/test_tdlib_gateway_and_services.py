"""End-to-end tests for TDLibGateway, AuthService, and ClientService."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from unittest.mock import Mock
import pytest

from nvgram.core.credentials import ApiCredentials, CredentialStore
from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    AuthErrorEvent,
    AuthStage,
    AuthStateChanged,
    CallStateChanged,
    NewMessageReceived,
    SecretChatUpdated,
    UserStatusChanged,
    MessageSendFailed,
    MessageSendSucceeded,
)
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.services.auth_service import AuthService
from nvgram.services.client_service import ClientService


class FakeTdTransport:
    """In-memory non-polling fake TDLib transport for deterministic async tests."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[bytes] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._incoming = asyncio.Queue()

    def create_client_id(self) -> int:
        return 1

    def execute(self, request: bytes) -> bytes | None:
        req = json.loads(request)
        if req.get("@type") == "getOption":
            return json.dumps({"@type": "optionValueString", "value": "1.8.72"}).encode()
        return json.dumps({"@type": "ok"}).encode()

    def send(self, client_id: int, request: bytes) -> None:
        req = json.loads(request)
        self.sent.append(req)
        # Auto-reply to correlated requests unless configured otherwise
        if "@extra" in req and self._incoming is not None:
            if req.get("@type") == "checkAuthenticationCode" and req.get("code") == "00000":
                self.push({"@type": "error", "code": 400, "message": "PHONE_CODE_INVALID", "@extra": req["@extra"]})
            else:
                self.push({"@type": "ok", "@extra": req["@extra"]})

    def receive(self, timeout: float) -> bytes | None:
        assert self._loop is not None and self._incoming is not None
        fut = asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(self._incoming.get(), timeout=timeout),
            self._loop,
        )
        try:
            return fut.result(timeout=timeout + 0.5)
        except Exception:
            return None

    def push(self, payload: dict[str, Any]) -> None:
        assert self._loop is not None and self._incoming is not None
        raw = json.dumps(payload).encode("utf-8")
        self._loop.call_soon_threadsafe(self._incoming.put_nowait, raw)


@pytest.mark.asyncio
async def test_auth_flow_and_client_updates(tmp_path: Path, monkeypatch) -> None:
    vault = Mock()
    vault.get.return_value = None
    vault.set.side_effect = lambda creds: setattr(vault.get, "return_value", creds)
    monkeypatch.setattr(CredentialStore, "_get_native_vault", lambda self: vault)

    bus = EventBus()
    transport = FakeTdTransport()
    transport.bind_loop(asyncio.get_running_loop())
    gateway = TDLibGateway(bus=bus, transport=transport, receive_timeout=0.05)
    creds = CredentialStore(data_dir=tmp_path / "nvgram")
    client = ClientService(bus=bus)
    auth = AuthService(gateway=gateway, bus=bus, credentials=creds)

    stages: list[AuthStage] = []
    errors: list[str] = []
    statuses: list[str] = []
    messages: list[str] = []
    calls: list[str] = []
    secret_chats: list[int] = []

    bus.subscribe(AuthStateChanged, lambda e: stages.append(e.stage), weak=False)
    bus.subscribe(AuthErrorEvent, lambda e: errors.append(e.message), weak=False)
    bus.subscribe(UserStatusChanged, lambda e: statuses.append(e.status_text), weak=False)
    bus.subscribe(NewMessageReceived, lambda e: messages.append(e.message["content"]["text"]["text"]), weak=False)
    bus.subscribe(CallStateChanged, lambda e: calls.append(e.state), weak=False)
    bus.subscribe(SecretChatUpdated, lambda e: secret_chats.append(e.secret_chat_id), weak=False)
    sent_ok: list[tuple[int, int]] = []
    sent_failed: list[str] = []
    bus.subscribe(
        MessageSendSucceeded,
        lambda e: sent_ok.append((e.old_message_id, int(e.message.get("id", 0)))),
        weak=False,
    )
    bus.subscribe(MessageSendFailed, lambda e: sent_failed.append(e.error), weak=False)

    await gateway.start()
    try:
        # 1. TDLib asks for parameters -> first launch has no creds -> NEED_CREDENTIALS
        transport.push({"@type": "updateAuthorizationState", "authorization_state": {"@type": "authorizationStateWaitTdlibParameters"}})
        await asyncio.sleep(0.05)
        assert stages[-1] == AuthStage.NEED_CREDENTIALS

        # 2. User submits api_id & api_hash -> saved in keyring & sent to TDLib
        await auth.submit_credentials(123456, "my_secret_hash")
        assert creds.get_credentials() == ApiCredentials(123456, "my_secret_hash")
        assert any(req["@type"] == "setTdlibParameters" for req in transport.sent)

        # 3. Phone -> Code (wrong then right) -> 2FA Password -> Ready
        transport.push({"@type": "updateAuthorizationState", "authorization_state": {"@type": "authorizationStateWaitPhoneNumber"}})
        await asyncio.sleep(0.05)
        assert stages[-1] == AuthStage.WAIT_PHONE_NUMBER

        await auth.submit_phone("+15550001234")
        transport.push({"@type": "updateAuthorizationState", "authorization_state": {"@type": "authorizationStateWaitCode", "code_info": {"type": {"@type": "authenticationCodeTypeTelegramMessage"}}}})
        await asyncio.sleep(0.05)
        assert stages[-1] == AuthStage.WAIT_CODE

        await auth.submit_code("00000")
        assert errors == ["PHONE_CODE_INVALID"]

        await auth.submit_code("12345")
        transport.push({"@type": "updateAuthorizationState", "authorization_state": {"@type": "authorizationStateWaitPassword", "password_hint": "dog"}})
        await asyncio.sleep(0.05)
        assert stages[-1] == AuthStage.WAIT_PASSWORD

        await auth.submit_password("hunter2")
        transport.push({"@type": "updateAuthorizationState", "authorization_state": {"@type": "authorizationStateReady"}})
        await asyncio.sleep(0.05)
        assert stages[-1] == AuthStage.READY

        # 4. Live ClientService updates: User, Status, Chat, Message, SecretChat, Call
        transport.push({"@type": "updateUser", "user": {"id": 42, "first_name": "Ethan", "status": {"@type": "userStatusRecently"}}})
        transport.push({"@type": "updateUserStatus", "user_id": 42, "status": {"@type": "userStatusOnline"}})
        transport.push({"@type": "updateNewChat", "chat": {"id": 42, "title": "Ethan", "unread_count": 1}})
        transport.push({"@type": "updateNewMessage", "message": {"id": 1001, "chat_id": 42, "content": {"@type": "messageText", "text": {"text": "Hello from TDLib!"}}}})
        transport.push({"@type": "updateSecretChat", "secret_chat": {"id": 77, "user_id": 42, "state": {"@type": "secretChatStateReady"}}})
        transport.push({"@type": "updateCall", "call": {"id": 9, "user_id": 42, "is_video": True, "is_outgoing": False, "state": {"@type": "callStatePending"}}})
        await asyncio.sleep(0.08)

        assert client.users[42]["first_name"] == "Ethan"
        assert statuses == ["online"]
        assert client.chats[42]["title"] == "Ethan"
        assert messages == ["Hello from TDLib!"]
        assert secret_chats == [77]
        assert calls == ["callStatePending"]

        # 4b. Sending a message: the temporary id is replaced by the real one
        transport.push(
            {
                "@type": "updateMessageSendSucceeded",
                "old_message_id": -1001,
                "message": {"id": 2001, "chat_id": 42, "is_outgoing": True},
            }
        )
        transport.push(
            {
                "@type": "updateMessageSendFailed",
                "old_message_id": -1002,
                "message": {"id": -1002, "chat_id": 42, "is_outgoing": True},
                "error": {"@type": "error", "code": 400, "message": "CHAT_WRITE_FORBIDDEN"},
            }
        )
        await asyncio.sleep(0.08)
        assert sent_ok == [(-1001, 2001)]
        assert sent_failed == ["CHAT_WRITE_FORBIDDEN"]

        # 5. Chat positions & Archive sorting
        transport.push({"@type": "updateNewChat", "chat": {"id": 100, "title": "Pinned", "positions": [{"list": {"@type": "chatListMain"}, "order": "200"}]}})
        transport.push({"@type": "updateNewChat", "chat": {"id": 101, "title": "Archived", "positions": [{"list": {"@type": "chatListArchive"}, "order": "150"}]}})
        transport.push({"@type": "updateChatPosition", "chat_id": 42, "position": {"list": {"@type": "chatListMain"}, "order": "100"}})
        await asyncio.sleep(0.05)

        main_chats = client.get_sorted_chats("chatListMain")
        archive_chats = client.get_sorted_chats("chatListArchive")
        assert [c["id"] for c in main_chats] == [100, 42]
        assert [c["id"] for c in archive_chats] == [101]
        assert client.get_archive_count() == 1
    finally:
        auth.close()
        client.close()
        await gateway.stop()


class _SilentTransport(FakeTdTransport):
    """Accepts requests and never answers them, so they stay pending."""

    def send(self, client_id: int, request: bytes) -> None:
        self.sent.append(json.loads(request))


class _BrokenSendTransport(FakeTdTransport):
    """Fails on correlated requests, as a closed TDLib client would."""

    def send(self, client_id: int, request: bytes) -> None:
        req = json.loads(request)
        if "@extra" in req:
            raise RuntimeError("TDLib client is closed")
        super().send(client_id, request)


def _silent_gateway(transport: FakeTdTransport) -> TDLibGateway:
    transport.bind_loop(asyncio.get_running_loop())
    return TDLibGateway(bus=EventBus(), transport=transport, receive_timeout=0.05)


@pytest.mark.asyncio
async def test_cancelled_request_does_not_leak_a_pending_future() -> None:
    gateway = _silent_gateway(_SilentTransport())
    await gateway.start()
    try:
        task = asyncio.create_task(gateway.request({"@type": "getMe"}))
        await asyncio.sleep(0.05)
        assert len(gateway._pending) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert gateway._pending == {}, "a cancelled request left its future behind"
    finally:
        await gateway.stop()


@pytest.mark.asyncio
async def test_request_that_cannot_be_sent_does_not_leak_a_pending_future() -> None:
    gateway = _silent_gateway(_BrokenSendTransport())
    await gateway.start()
    try:
        with pytest.raises(RuntimeError):
            await gateway.request({"@type": "getMe"})
        assert gateway._pending == {}, "a failed send left its future behind"
    finally:
        await gateway.stop()


@pytest.mark.asyncio
async def test_stop_finishes_without_leaving_tasks_behind() -> None:
    gateway = _silent_gateway(_SilentTransport())
    await gateway.start()
    await gateway.stop()
    assert gateway._reader_task is None
    assert gateway._dispatch_task is None
    lingering = [
        task
        for task in asyncio.all_tasks()
        if task is not asyncio.current_task() and not task.done()
    ]
    assert lingering == [], f"stop() left tasks running: {lingering}"


def test_split_telegram_message_respects_utf16_limit_and_boundaries() -> None:
    from nvgram.services.message_service import split_telegram_message

    assert split_telegram_message("") == []
    assert split_telegram_message("hello") == ["hello"]

    # Paragraph split under a small limit
    text = ("Paragraph one. " * 20).strip() + "\n\n" + ("Paragraph two. " * 20).strip()
    parts = split_telegram_message(text, max_units=320)
    assert len(parts) == 2
    assert all(len(p.encode("utf-16-le")) // 2 <= 320 for p in parts)
    assert parts[0].startswith("Paragraph one.") and parts[1].startswith("Paragraph two.")

    # Emoji (2 UTF-16 code units each) never splits mid-surrogate
    emoji_text = "🎄" * 2500
    emoji_parts = split_telegram_message(emoji_text, max_units=4096)
    assert len(emoji_parts) == 2
    assert all(len(p.encode("utf-16-le")) // 2 <= 4096 for p in emoji_parts)
    assert "".join(emoji_parts) == emoji_text
