from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nvgram.core.event_bus import EventBus
from nvgram.core.protocol import (
    FLATPAK_DESKTOP_ID,
    SingleInstanceBridge,
    _get_mimeapps_default,
    _set_mimeapps_default,
    extract_urls_from_argv,
    is_tg_protocol_registered,
    register_tg_protocol,
)
from nvgram.services.link_service import (
    LinkService,
    is_telegram_url,
    parse_telegram_url,
    server_to_tdlib_message_id,
)
from nvgram.ui.chat_panel import extract_message_interactive_items


def test_is_telegram_url_detection() -> None:
    assert is_telegram_url("https://t.me/telegram")
    assert is_telegram_url("http://t.me/c/123456/78")
    assert is_telegram_url("t.me/durov/1")
    assert is_telegram_url("https://telegram.me/durov")
    assert is_telegram_url("https://telegram.dog/durov")
    assert is_telegram_url("tg://resolve?domain=telegram&post=12")
    assert is_telegram_url("TG://privatepost?channel=123&post=45")
    assert not is_telegram_url("https://example.com/t.me/foo")
    assert not is_telegram_url("mailto:user@example.com")


def test_parse_t_me_and_tg_urls() -> None:
    pub = parse_telegram_url("https://t.me/mygroup/42")
    assert pub is not None
    assert pub.kind == "public_link"
    assert pub.username == "mygroup"
    assert pub.post_id == 42

    topic = parse_telegram_url("https://t.me/s/myforum/10/42")
    assert topic is not None
    assert topic.kind == "public_link"
    assert topic.username == "myforum"
    assert topic.thread_id == 10
    assert topic.post_id == 42

    priv = parse_telegram_url("https://t.me/c/1234567890/99")
    assert priv is not None
    assert priv.kind == "private_post"
    assert priv.channel_id == 1234567890
    assert priv.chat_id == -1001234567890
    assert priv.post_id == 99

    inv1 = parse_telegram_url("https://t.me/+AbCdEf123")
    assert inv1 is not None and inv1.kind == "invite" and inv1.invite_hash == "AbCdEf123"

    inv2 = parse_telegram_url("tg://join?invite=SecretHash")
    assert inv2 is not None and inv2.kind == "invite" and inv2.invite_hash == "SecretHash"

    tg_res = parse_telegram_url("tg://resolve?domain=@telegram&thread=5&post=120")
    assert tg_res is not None
    assert tg_res.kind == "public_link"
    assert tg_res.username == "telegram"
    assert tg_res.thread_id == 5
    assert tg_res.post_id == 120

    tg_priv = parse_telegram_url("tg://privatepost?channel=987654&post=33")
    assert tg_priv is not None
    assert tg_priv.kind == "private_post"
    assert tg_priv.chat_id == -1000000987654
    assert tg_priv.post_id == 33

    tg_usr = parse_telegram_url("tg://user?id=555111")
    assert tg_usr is not None and tg_usr.kind == "user" and tg_usr.user_id == 555111

    tg_open = parse_telegram_url("tg://openmessage?user_id=555111&message_id=77")
    assert tg_open is not None
    assert tg_open.kind == "open_message"
    assert tg_open.user_id == 555111
    assert tg_open.post_id == 77

    assert parse_telegram_url("tg://settings").kind == "settings"  # type: ignore[union-attr]
    assert parse_telegram_url("tg://contacts").kind == "contacts"  # type: ignore[union-attr]


class _FakeGateway:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        return self._handler(payload)


@pytest.mark.asyncio
async def test_link_service_resolves_message_channel_and_invite() -> None:
    bus = EventBus()
    client = SimpleNamespace(chats={})

    async def _check_invite(_link: str) -> dict[str, Any]:
        return {"chat_id": 0}

    async def _join_invite(_link: str) -> dict[str, Any]:
        return {"id": -100777}

    async def _open_private(uid: int) -> dict[str, Any]:
        return {"id": uid}

    chat_svc = SimpleNamespace(
        check_invite_link=_check_invite,
        join_by_invite_link=_join_invite,
        open_or_create_private_chat=_open_private,
        get_saved_messages_chat=lambda: None,
    )

    def _gw_handler(payload: dict[str, Any]) -> dict[str, Any]:
        t = payload["@type"]
        if t == "getMessageLinkInfo":
            if "/c/" in payload["url"]:
                raise RuntimeError("not cached")
            return {
                "chat_id": -100111222,
                "message_thread_id": 55,
                "message": {"id": 42 << 20},
            }
        if t == "getChat":
            return {"id": payload["chat_id"]}
        if t == "searchPublicChat":
            return {"id": -100333444}
        return {}

    gw = _FakeGateway(_gw_handler)
    svc = LinkService(gateway=gw, bus=bus, client=client, chat_svc=chat_svc)  # type: ignore[arg-type]

    # Public message link via getMessageLinkInfo
    res_pub = await svc.resolve("https://t.me/mygroup/42")
    assert res_pub.action == "open_chat"
    assert res_pub.chat_id == -100111222
    assert res_pub.message_id == (42 << 20)
    assert res_pub.message_thread_id == 55

    # Private channel post fallback computes -100<channel_id> and server_to_tdlib_message_id
    res_priv = await svc.resolve("https://t.me/c/1234567890/99")
    assert res_priv.action == "open_chat"
    assert res_priv.chat_id == -1001234567890
    assert res_priv.message_id == server_to_tdlib_message_id(99)

    # Public username without post_id
    res_user = await svc.resolve("https://t.me/somechannel")
    assert res_user.action == "open_chat"
    assert res_user.chat_id == -100333444
    assert res_user.message_id == 0

    # Invite link (not yet a member -> invite_preview)
    res_inv = await svc.resolve("https://t.me/+SecretInvite")
    assert res_inv.action == "invite_preview"
    assert res_inv.message == "https://t.me/+SecretInvite"

    # tg://user?id=...
    res_uid = await svc.resolve("tg://user?id=4242")
    assert res_uid.action == "open_chat"
    assert res_uid.chat_id == 4242

    # tg://settings
    assert (await svc.resolve("tg://settings")).action == "open_settings"


def test_extract_urls_from_argv() -> None:
    reg, urls = extract_urls_from_argv(
        [
            "--register-protocol",
            "tg://resolve?domain=telegram",
            "--open-url",
            "https://t.me/c/123/45",
            "https://example.com/ignored",
        ]
    )
    assert reg is True
    assert urls == ["tg://resolve?domain=telegram", "https://t.me/c/123/45"]


def test_linux_desktop_protocol_registration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only desktop file test")
    monkeypatch.setattr("nvgram.core.protocol.shutil.which", lambda _name: None)
    ok, msg = register_tg_protocol(command="/usr/bin/nvgram", desktop_dir=tmp_path)
    assert ok is True
    assert "nvgram.desktop" in msg
    desktop = tmp_path / "nvgram.desktop"
    assert desktop.exists()
    content = desktop.read_text(encoding="utf-8")
    assert "MimeType=x-scheme-handler/tg;" in content
    assert 'Exec="/usr/bin/nvgram" %u' in content


@pytest.mark.asyncio
async def test_single_instance_bridge_ipc(tmp_path: Path) -> None:
    bridge = SingleInstanceBridge(data_dir=tmp_path)
    received: list[tuple[list[str], bool]] = []
    done = asyncio.Event()

    def _on_msg(urls: list[str], focus: bool) -> None:
        received.append((urls, focus))
        done.set()

    await bridge.start_server(_on_msg)
    try:
        sent = await asyncio.to_thread(
            bridge.try_send, ["tg://resolve?domain=telegram", "https://example.com"]
        )
        assert sent is True
        await asyncio.wait_for(done.wait(), timeout=2.0)
        assert received == [(["tg://resolve?domain=telegram"], True)]
    finally:
        await bridge.stop()


def test_extract_message_interactive_items_includes_tg_scheme() -> None:
    msg = {
        "id": 10,
        "content": {
            "@type": "messageText",
            "text": {
                "text": "Open tg://resolve?domain=telegram or https://t.me/c/123456/78",
                "entities": [],
            },
        },
    }
    items = extract_message_interactive_items(msg)
    urls = [it["value"] for it in items if it["kind"] == "url"]
    assert "tg://resolve?domain=telegram" in urls
    assert "https://t.me/c/123456/78" in urls


@pytest.mark.asyncio
async def test_linux_call_shortcuts_use_private_socket(tmp_path):
    import sys
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")
    bridge = SingleInstanceBridge(tmp_path)
    actions = asyncio.Queue()
    await bridge.start_server(lambda *args: None, actions.put_nowait)
    try:
        assert (tmp_path / "nvgram.sock").stat().st_mode & 0o777 == 0o600
        assert not bridge.try_send([], action="unknown")
        assert await asyncio.to_thread(bridge.try_send, [], action="mute")
        assert await asyncio.wait_for(actions.get(), 2) == "mute"
    finally:
        await bridge.stop()


def test_is_tg_protocol_registered_checks_exec_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only desktop file test")
    monkeypatch.setattr("nvgram.core.protocol.shutil.which", lambda _name: None)
    monkeypatch.setattr("nvgram.core.protocol.is_flatpak", lambda: False)

    missing_exe = tmp_path / "missing-nvgram"
    register_tg_protocol(command=str(missing_exe), desktop_dir=tmp_path)
    assert is_tg_protocol_registered(desktop_dir=tmp_path) is False

    valid_exe = tmp_path / "nvgram-bin"
    valid_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    register_tg_protocol(command=str(valid_exe), desktop_dir=tmp_path)
    assert is_tg_protocol_registered(desktop_dir=tmp_path) is True


def test_flatpak_protocol_registration_updates_host_mimeapps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only Flatpak test")
    mimeapps = tmp_path / "mimeapps.list"
    mimeapps.write_text(
        "[Default Applications]\n"
        "text/plain=gedit.desktop\n"
        "x-scheme-handler/tg=org.telegram.desktop.desktop\n\n"
        "[Added Associations]\n"
        "text/plain=gedit.desktop;\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("nvgram.core.protocol.is_flatpak", lambda: True)
    monkeypatch.setattr("nvgram.core.protocol._host_mimeapps_path", lambda: mimeapps)

    assert is_tg_protocol_registered() is False
    ok, msg = register_tg_protocol()
    assert ok is True
    assert FLATPAK_DESKTOP_ID in msg
    assert is_tg_protocol_registered() is True
    assert _get_mimeapps_default(mimeapps) == FLATPAK_DESKTOP_ID
    text = mimeapps.read_text(encoding="utf-8")
    assert "text/plain=gedit.desktop" in text
    assert "[Added Associations]" in text


def test_set_mimeapps_default_creates_section_if_missing(tmp_path: Path) -> None:
    mimeapps = tmp_path / "mimeapps.list"
    assert _set_mimeapps_default(mimeapps, "nvgram.desktop") is True
    assert _get_mimeapps_default(mimeapps) == "nvgram.desktop"


@pytest.mark.asyncio
async def test_single_instance_bridge_peer_socket_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only socket test")
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="nvg-") as short_dir:
        base = Path(short_dir)
        monkeypatch.setattr(Path, "home", lambda: base)
        native_dir = base / ".local" / "share" / "nvgram"
        flatpak_dir = base / ".var" / "app" / "in.ashuchoudhury.nvgram" / "data" / "nvgram"

        flatpak_bridge = SingleInstanceBridge(flatpak_dir)
        native_bridge = SingleInstanceBridge(native_dir)
        received: list[tuple[list[str], bool]] = []
        done = asyncio.Event()

        def _on_msg(urls: list[str], focus: bool) -> None:
            received.append((urls, focus))
            done.set()

        await flatpak_bridge.start_server(_on_msg)
        try:
            sent = await asyncio.to_thread(
                native_bridge.try_send, ["tg://resolve?domain=nvgram"]
            )
            assert sent is True
            await asyncio.wait_for(done.wait(), timeout=2.0)
            assert received == [(["tg://resolve?domain=nvgram"], True)]
        finally:
            await flatpak_bridge.stop()
