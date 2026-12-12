"""Live smoke test against the real TDLib C++ binary (libtdjson)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import keyring
import pytest

from nvgram.core.credentials import CredentialStore
from nvgram.core.event_bus import EventBus
from nvgram.core.events import AuthStage, AuthStateChanged
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.services.auth_service import AuthService


@pytest.mark.asyncio
async def test_live_tdlib_emits_need_credentials(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(keyring, "get_password", lambda s, u: None)

    bus = EventBus()
    gateway = TDLibGateway(bus=bus, receive_timeout=0.2)
    creds = CredentialStore(data_dir=tmp_path / "nvgram")
    auth = AuthService(gateway=gateway, bus=bus, credentials=creds)

    ready_event = asyncio.Event()
    observed: list[AuthStage] = []

    def on_auth(ev: AuthStateChanged) -> None:
        observed.append(ev.stage)
        if ev.stage == AuthStage.NEED_CREDENTIALS:
            ready_event.set()

    bus.subscribe(AuthStateChanged, on_auth, weak=False)

    ver = gateway.execute({"@type": "getOption", "name": "version"})
    assert ver is not None and ver["value"] == "1.8.72"

    await gateway.start()
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=5.0)
        assert AuthStage.NEED_CREDENTIALS in observed
    finally:
        auth.close()
        await gateway.stop()
