"""Tests for the TDLib <-> ntgcalls call bridge.

Two things are asserted here that the rest of the suite could not catch:

* Every TDLib request the call service builds uses the exact function and field
  names of the official ``td_api.tl`` schema (checked against TDLib 1.8.71).
  The old fake transport answered invented shapes (``groupCallId.group_call_id``,
  ``joinGroupCall`` with a bare ``group_call_id``), so wrong requests looked fine.
* ntgcalls is replaced by a recorder, so the WebRTC side of the bridge is
  verified on machines with no sound server at all.
"""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

import nvgram.media.call_service as call_service_mod
from nvgram.core.event_bus import EventBus
from nvgram.core.events import CallStateChanged, SpeechAnnounceRequested, TDLibUpdateEvent
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.media.call_service import CallService

MY_USER_ID = 999
PEER_USER_ID = 42
CALL_ID = 500
GROUP_CALL_ID = 555
GROUP_CHAT_ID = 10
ENCRYPTION_KEY = bytes(range(32))


# --------------------------------------------------------------------------- #
# Fake ntgcalls
# --------------------------------------------------------------------------- #


class _Device:
    def __init__(self, name: str, metadata: str) -> None:
        self.name = name
        self.metadata = metadata


class _FakeWebRTC:
    """Records every ntgcalls call instead of opening real media streams."""

    instances: list[_FakeWebRTC] = []
    fail_on: str | None = None

    def __init__(self) -> None:
        self.ops: list[tuple[str, tuple[Any, ...]]] = []
        self.signaling_cb = None
        self.connection_cb = None
        _FakeWebRTC.instances.append(self)

    # -- registration --
    def on_signaling_data(self, cb: Any) -> None:
        self.signaling_cb = cb

    def on_connection_change(self, cb: Any) -> None:
        self.connection_cb = cb

    # -- static surface --
    @staticmethod
    def get_media_devices() -> Any:
        return SimpleNamespace(
            microphone=[_Device("Test Mic", '{"id":"mic"}')],
            speaker=[_Device("Test Speaker", '{"id":"spk"}')],
        )

    @staticmethod
    def get_protocol() -> Any:
        return SimpleNamespace(
            min_layer=92,
            max_layer=92,
            udp_p2p=True,
            udp_reflector=True,
            library_versions=["13.0.0"],
        )

    # -- operations --
    def _record(self, name: str, *args: Any) -> None:
        if _FakeWebRTC.fail_on == name:
            raise RuntimeError(f"forced {name} failure")
        self.ops.append((name, args))

    async def create_p2p_call(self, user_id: int) -> None:
        self._record("create_p2p_call", user_id)

    async def skip_exchange(self, user_id: int, key: bytes, is_outgoing: bool) -> None:
        self._record("skip_exchange", user_id, key, is_outgoing)

    async def connect_p2p(
        self,
        user_id: int,
        servers: Any,
        versions: Any,
        p2p_allowed: bool,
        custom_parameters: Any,
    ) -> None:
        self._record(
            "connect_p2p", user_id, list(servers), list(versions), p2p_allowed, custom_parameters
        )

    async def set_stream_sources(self, key: int, mode: Any, media: Any) -> None:
        self._record("set_stream_sources", key, mode, media)

    async def send_signaling_data(self, key: int, data: bytes) -> None:
        self._record("send_signaling_data", key, data)

    async def mute(self, key: int) -> None:
        self._record("mute", key)

    async def unmute(self, key: int) -> None:
        self._record("unmute", key)

    async def stop(self, key: int) -> None:
        self._record("stop", key)

    async def create_call(self, chat_id: int) -> str:
        self._record("create_call", chat_id)
        return json.dumps({"ufrag": "u", "pwd": "p", "ssrc": 257735490})

    async def connect(self, chat_id: int, params: str, is_presentation: bool) -> None:
        self._record("connect", chat_id, params, is_presentation)

    def names(self) -> list[str]:
        return [name for name, _ in self.ops]

    def args_of(self, name: str) -> list[tuple[Any, ...]]:
        return [args for op, args in self.ops if op == name]


def _fake_ntgcalls() -> Any:
    return SimpleNamespace(
        NTgCalls=_FakeWebRTC,
        StreamMode=SimpleNamespace(CAPTURE="CAPTURE", PLAYBACK="PLAYBACK"),
        MediaSource=SimpleNamespace(DEVICE="DEVICE"),
        AudioDescription=lambda *args: ("AudioDescription", args),
        MediaDescription=lambda **kwargs: ("MediaDescription", kwargs),
        RTCServer=lambda *args: ("RTCServer", args),
    )


# --------------------------------------------------------------------------- #
# Fake TDLib transport
# --------------------------------------------------------------------------- #


class _CallTransport:
    """Answers requests with the response object TDLib documents for that call."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[bytes] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.overrides: dict[str, Any] = {}
        self._next_call_id = CALL_ID

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._incoming = asyncio.Queue()

    def create_client_id(self) -> int:
        return 1

    def execute(self, request: bytes) -> bytes | None:
        return json.dumps({"@type": "ok"}).encode()

    def response_for(self, req_type: str) -> dict[str, Any]:
        if req_type in self.overrides:
            return dict(self.overrides[req_type])
        match req_type:
            case "createCall":
                # td_api: createCall ... = CallId; callId{id:int32}
                self._next_call_id += 1
                return {"@type": "callId", "id": self._next_call_id - 1}
            case "createVideoChat":
                # td_api: createVideoChat ... = GroupCallId; groupCallId{id:int32}
                return {"@type": "groupCallId", "id": GROUP_CALL_ID}
            case "joinVideoChat":
                # td_api: joinVideoChat ... = Text; text{text:string}
                return {"@type": "text", "text": '{"transport":{"ufrag":"peer"}}'}
            case "getMe":
                return {"@type": "user", "id": MY_USER_ID, "first_name": "Me"}
            case _:
                return {"@type": "ok"}

    def send(self, client_id: int, request: bytes) -> None:
        req = json.loads(request)
        self.sent.append(req)
        extra = req.get("@extra")
        if extra is None or self._incoming is None or self._loop is None:
            return
        resp = self.response_for(str(req.get("@type")))
        resp["@extra"] = extra
        self._loop.call_soon_threadsafe(self._incoming.put_nowait, json.dumps(resp).encode())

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

    def types(self) -> list[str]:
        return [str(req.get("@type")) for req in self.sent]

    def only(self, req_type: str) -> dict[str, Any]:
        matches = [req for req in self.sent if req.get("@type") == req_type]
        assert matches, f"no {req_type} request was sent, sent: {self.types()}"
        return matches[-1]


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #


class _Harness:
    def __init__(self, bus: EventBus, transport: _CallTransport, gateway: TDLibGateway, svc: CallService):
        self.bus = bus
        self.transport = transport
        self.gateway = gateway
        self.svc = svc
        self.webrtc = _FakeWebRTC.instances[-1]
        self.announcements: list[str] = []

    async def publish(self, update_type: str, **data: Any) -> None:
        await self.bus.publish(TDLibUpdateEvent(update_type=update_type, data=data))

    async def call_ready(self, call_id: int = CALL_ID, *, is_outgoing: bool = True) -> None:
        await self.publish(
            "updateCall",
            call={
                "id": call_id,
                "user_id": PEER_USER_ID,
                "is_outgoing": is_outgoing,
                "is_video": False,
                "state": {
                    "@type": "callStateReady",
                    "protocol": {"@type": "callProtocol", "library_versions": ["13.0.0"]},
                    "servers": [
                        {
                            "@type": "callServer",
                            "id": 1,
                            "ip_address": "1.2.3.4",
                            "ipv6_address": "",
                            "port": 443,
                            "type": {
                                "@type": "callServerTypeTelegramReflector",
                                "peer_tag": base64.b64encode(b"peer-tag").decode(),
                                "is_tcp": False,
                            },
                        },
                        {
                            "@type": "callServer",
                            "id": 2,
                            "ip_address": "5.6.7.8",
                            "ipv6_address": "",
                            "port": 3478,
                            "type": {
                                "@type": "callServerTypeWebrtc",
                                "username": "user",
                                "password": "pass",
                                "supports_turn": True,
                                "supports_stun": True,
                            },
                        },
                    ],
                    "config": "{}",
                    "encryption_key": base64.b64encode(ENCRYPTION_KEY).decode(),
                    "emojis": ["🐱", "🐶"],
                    "allow_p2p": True,
                    "is_group_call_supported": False,
                    "custom_parameters": '{"custom":true}',
                },
            },
        )


@pytest_asyncio.fixture
async def harness(monkeypatch: pytest.MonkeyPatch) -> Any:
    _FakeWebRTC.instances.clear()
    _FakeWebRTC.fail_on = None
    monkeypatch.setattr(call_service_mod, "ntgcalls", _fake_ntgcalls())

    bus = EventBus()
    transport = _CallTransport()
    transport.bind(asyncio.get_running_loop())
    gateway = TDLibGateway(bus=bus, transport=transport, receive_timeout=0.05)
    svc = CallService(gateway=gateway, bus=bus)
    announcements: list[str] = []

    async def _capture(event: SpeechAnnounceRequested) -> None:
        announcements.append(event.text)

    bus.subscribe(SpeechAnnounceRequested, _capture, weak=False)
    await gateway.start()
    # The fake WebRTC is created lazily on first use; make one so tests can reach it.
    svc._ensure_webrtc()
    h = _Harness(bus, transport, gateway, svc)
    h.announcements = announcements
    try:
        yield h
    finally:
        svc.close()
        await gateway.stop()


# --------------------------------------------------------------------------- #
# 1-on-1 calls
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_outgoing_call_uses_schema_correct_protocol(harness: _Harness) -> None:
    call_id = await harness.svc.start_call(PEER_USER_ID)

    assert call_id == CALL_ID
    req = harness.transport.only("createCall")
    assert req["user_id"] == PEER_USER_ID
    assert req["is_video"] is False
    protocol = req["protocol"]
    assert protocol["@type"] == "callProtocol"
    assert protocol["udp_p2p"] is True
    assert protocol["udp_reflector"] is True
    # Layers and library versions come from this ntgcalls build, not a hardcoded list.
    assert protocol["min_layer"] == 92
    assert protocol["max_layer"] == 92
    assert protocol["library_versions"] == ["13.0.0"]
    assert harness.svc.calls[call_id].is_outgoing is True
    assert harness.svc.active_call_id == call_id


@pytest.mark.asyncio
async def test_call_ready_starts_p2p_media_in_order(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready()

    ops = harness.webrtc.names()
    assert ops.index("create_p2p_call") < ops.index("skip_exchange") < ops.index("connect_p2p")
    assert ops.index("set_stream_sources") < ops.index("connect_p2p")
    assert ops.index("connect_p2p") < len(ops) - 1 - ops[::-1].index("set_stream_sources")
    assert harness.webrtc.args_of("create_p2p_call") == [(PEER_USER_ID,)]
    assert harness.webrtc.args_of("skip_exchange") == [(PEER_USER_ID, ENCRYPTION_KEY, True)]

    # Both audio streams are attached, keyed by the peer user id.
    streams = {args[1]: args[2] for args in harness.webrtc.args_of("set_stream_sources")}
    assert set(streams) == {"CAPTURE", "PLAYBACK"}
    assert streams["CAPTURE"][1]["microphone"][1][3] == '{"id":"mic"}'
    assert streams["PLAYBACK"][1]["speaker"][1][3] == '{"id":"spk"}'

    (user_id, servers, versions, p2p_allowed, custom) = harness.webrtc.args_of("connect_p2p")[0]
    assert user_id == PEER_USER_ID
    assert versions == ["13.0.0"]
    assert p2p_allowed is True
    assert custom == '{"custom":true}'
    assert len(servers) == 2
    reflector = servers[0][1]
    assert reflector[1] == "1.2.3.4" and reflector[3] == 443
    assert reflector[8] is False and reflector[9] == b"peer-tag"
    webrtc_server = servers[1][1]
    assert webrtc_server[4] == "user" and webrtc_server[6] is True

    session = harness.svc.calls[CALL_ID]
    assert session.media_started is True
    assert session.connected_at is None  # WebRTC has not reported CONNECTED yet.
    assert session.emojis == ("🐱", "🐶")


@pytest.mark.asyncio
async def test_signaling_is_bridged_both_ways(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready()

    # Telegram -> ntgcalls
    payload = b"\x01\x02sdp-offer"
    await harness.publish(
        "updateNewCallSignalingData",
        call_id=CALL_ID,
        data=base64.b64encode(payload).decode(),
    )
    assert harness.webrtc.args_of("send_signaling_data") == [(PEER_USER_ID, payload)]

    # ntgcalls -> Telegram
    assert harness.webrtc.signaling_cb is not None
    harness.webrtc.signaling_cb(PEER_USER_ID, b"answer")
    req = harness.transport.only("sendCallSignalingData")
    assert req["call_id"] == CALL_ID
    assert base64.b64decode(req["data"]) == b"answer"


@pytest.mark.asyncio
async def test_signaling_arriving_before_media_is_buffered(harness: _Harness) -> None:
    """The peer's SDP must survive arriving before our ntgcalls call exists."""
    await harness.svc.start_call(PEER_USER_ID)
    await harness.publish(
        "updateNewCallSignalingData",
        call_id=CALL_ID,
        data=base64.b64encode(b"early-offer").decode(),
    )
    assert harness.webrtc.args_of("send_signaling_data") == []

    await harness.call_ready()
    assert harness.webrtc.args_of("send_signaling_data") == [(PEER_USER_ID, b"early-offer")]


@pytest.mark.asyncio
async def test_hang_up_sends_discard_call_with_required_fields(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready()
    harness.svc._on_connection_change(PEER_USER_ID, SimpleNamespace(state="CONNECTED"))
    await harness.svc.hang_up(CALL_ID)

    req = harness.transport.only("discardCall")
    assert req["call_id"] == CALL_ID
    # discardCall requires invite_link; omitting it makes TDLib reject the request.
    assert req["invite_link"] == ""
    assert req["is_disconnected"] is True
    assert req["is_video"] is False
    assert req["connection_id"] == 0
    assert isinstance(req["duration"], int)
    assert ("stop", (PEER_USER_ID,)) in harness.webrtc.ops
    assert CALL_ID not in harness.svc.calls
    assert harness.svc.active_call_id is None


@pytest.mark.asyncio
async def test_cancelling_a_ringing_call_is_not_disconnected(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.svc.hang_up(CALL_ID)

    req = harness.transport.only("discardCall")
    assert req["is_disconnected"] is False
    assert req["duration"] == 0


@pytest.mark.asyncio
async def test_incoming_call_is_registered_and_accepted(harness: _Harness) -> None:
    await harness.publish(
        "updateCall",
        call={
            "id": CALL_ID,
            "user_id": PEER_USER_ID,
            "is_outgoing": False,
            "is_video": False,
            "state": {"@type": "callStatePending", "is_created": True, "is_received": False},
        },
    )
    session = harness.svc.calls[CALL_ID]
    assert session.is_outgoing is False
    assert session.state == "callStatePending"

    await harness.svc.accept_call(CALL_ID)
    req = harness.transport.only("acceptCall")
    assert req["call_id"] == CALL_ID
    assert req["protocol"]["@type"] == "callProtocol"
    assert harness.svc.active_call_id == CALL_ID

    await harness.call_ready(is_outgoing=False)
    assert harness.webrtc.args_of("skip_exchange") == [(PEER_USER_ID, ENCRYPTION_KEY, False)]


@pytest.mark.asyncio
async def test_terminal_state_tears_the_call_down(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready()
    await harness.publish(
        "updateCall",
        call={
            "id": CALL_ID,
            "user_id": PEER_USER_ID,
            "is_outgoing": True,
            "is_video": False,
            "state": {"@type": "callStateDiscarded", "reason": {"@type": "callDiscardReasonHangup"}},
        },
    )
    assert CALL_ID not in harness.svc.calls
    assert harness.svc.active_call_id is None
    assert ("stop", (PEER_USER_ID,)) in harness.webrtc.ops


@pytest.mark.asyncio
async def test_media_failure_announces_and_discards(harness: _Harness) -> None:
    """A broken media start must not leave a silently dead call."""
    await harness.svc.start_call(PEER_USER_ID)
    _FakeWebRTC.fail_on = "connect_p2p"
    await harness.call_ready()

    assert any("failed" in text.lower() for text in harness.announcements)
    req = harness.transport.only("discardCall")
    assert req["call_id"] == CALL_ID
    assert CALL_ID not in harness.svc.calls


@pytest.mark.asyncio
async def test_multi_call_hold_and_switch_restore_microphone(harness: _Harness) -> None:
    first = await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready(call_id=first)
    second = await harness.svc.start_call(1000)
    assert harness.svc.calls[first].is_held is True
    assert ("mute", (PEER_USER_ID,)) in harness.webrtc.ops

    await harness.svc.switch_call(first)
    assert harness.svc.calls[second].is_held is True
    assert harness.svc.calls[first].is_held is False
    assert ("unmute", (PEER_USER_ID,)) in harness.webrtc.ops


@pytest.mark.asyncio
async def test_set_muted_from_the_ui_thread_reaches_ntgcalls(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await harness.call_ready()
    # Called synchronously, exactly as CallDialog does from the wx thread.
    harness.svc.set_muted(CALL_ID, True)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert ("mute", (PEER_USER_ID,)) in harness.webrtc.ops
    assert harness.svc.calls[CALL_ID].is_muted is True


# --------------------------------------------------------------------------- #
# Group voice chats
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_create_group_call_reads_group_call_id(harness: _Harness) -> None:
    gc_id = await harness.svc.create_group_call(GROUP_CHAT_ID, title="Weekly Sync")

    assert gc_id == GROUP_CALL_ID
    req = harness.transport.only("createVideoChat")
    assert req["chat_id"] == GROUP_CHAT_ID
    assert req["title"] == "Weekly Sync"
    assert req["start_date"] == 0
    assert req["is_rtmp_stream"] is False
    assert GROUP_CALL_ID in harness.svc.group_calls


@pytest.mark.asyncio
async def test_join_group_call_uses_join_video_chat(harness: _Harness) -> None:
    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)

    req = harness.transport.only("joinVideoChat")
    assert req["group_call_id"] == GROUP_CALL_ID
    # None joins as the current user, which avoids a getMe round trip.
    assert req["participant_id"] is None
    assert req["invite_hash"] == ""
    params = req["join_parameters"]
    assert params["@type"] == "groupCallJoinParameters"
    assert params["is_muted"] is True
    assert params["is_my_video_enabled"] is False
    # audio_source_id must be the SSRC ntgcalls put in the payload.
    assert params["audio_source_id"] == 257735490
    assert json.loads(params["payload"])["ssrc"] == 257735490

    assert harness.webrtc.args_of("create_call") == [(GROUP_CHAT_ID,)]
    assert harness.webrtc.args_of("connect") == [
        (GROUP_CHAT_ID, '{"transport":{"ufrag":"peer"}}', False)
    ]
    # Microphone is attached to the chat before the join handshake completes.
    modes = [args[1] for args in harness.webrtc.args_of("set_stream_sources")]
    assert "CAPTURE" in modes


@pytest.mark.asyncio
async def test_group_call_mute_targets_own_participant(harness: _Harness) -> None:
    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    await harness.svc.toggle_group_call_mute(GROUP_CALL_ID, False)

    req = harness.transport.only("toggleGroupCallParticipantIsMuted")
    assert req["group_call_id"] == GROUP_CALL_ID
    assert req["participant_id"] == {"@type": "messageSenderUser", "user_id": MY_USER_ID}
    assert req["is_muted"] is False
    assert ("unmute", (GROUP_CHAT_ID,)) in harness.webrtc.ops
    assert harness.svc.group_calls[GROUP_CALL_ID].is_muted is False


@pytest.mark.asyncio
async def test_raise_hand_includes_participant(harness: _Harness) -> None:
    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    await harness.svc.raise_hand(GROUP_CALL_ID)

    req = harness.transport.only("toggleGroupCallParticipantIsHandRaised")
    assert req["group_call_id"] == GROUP_CALL_ID
    assert req["participant_id"] == {"@type": "messageSenderUser", "user_id": MY_USER_ID}
    assert req["is_hand_raised"] is True


@pytest.mark.asyncio
async def test_leave_group_call_tears_down_media(harness: _Harness) -> None:
    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    await harness.svc.leave_group_call(GROUP_CALL_ID)

    assert harness.transport.only("leaveGroupCall")["group_call_id"] == GROUP_CALL_ID
    assert ("stop", (GROUP_CHAT_ID,)) in harness.webrtc.ops
    assert GROUP_CALL_ID not in harness.svc.group_calls


@pytest.mark.asyncio
async def test_webrtc_connected_updates_session_and_announces(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)

    state_events: list[CallStateChanged] = []
    speech_events: list[SpeechAnnounceRequested] = []
    harness.bus.subscribe(CallStateChanged, state_events.append, weak=False)
    harness.bus.subscribe(SpeechAnnounceRequested, speech_events.append, weak=False)

    info = SimpleNamespace(
        state=SimpleNamespace(name="CONNECTED"),
        kind=SimpleNamespace(name="NORMAL"),
    )
    harness.svc._on_connection_change(PEER_USER_ID, info)
    await asyncio.sleep(0)

    assert harness.svc.calls[CALL_ID].webrtc_state == "CONNECTED"
    assert any(e.call_id == CALL_ID for e in state_events)
    assert any("Call connected" in e.text for e in speech_events)


@pytest.mark.asyncio
async def test_start_call_does_not_clobber_early_update_session(harness: _Harness) -> None:
    await harness.publish(
        "updateCall",
        call={
            "@type": "call",
            "id": CALL_ID,
            "user_id": PEER_USER_ID,
            "is_outgoing": True,
            "is_video": False,
            "state": {"@type": "callStateExchangingKeys"},
        },
    )

    await harness.svc.start_call(PEER_USER_ID)
    assert harness.svc.calls[CALL_ID].state == "callStateExchangingKeys"


@pytest.mark.asyncio
async def test_duplicate_call_ready_does_not_double_start_media(harness: _Harness) -> None:
    await harness.svc.start_call(PEER_USER_ID)
    await asyncio.gather(
        harness.call_ready(),
        harness.call_ready(),
    )
    assert harness.webrtc.names().count("connect_p2p") == 1


@pytest.mark.asyncio
async def test_external_pcm_and_simultaneous_speakers(harness, monkeypatch):
    from array import array
    from unittest.mock import AsyncMock, MagicMock

    mod = call_service_mod
    ntg = mod.ntgcalls
    ntg.MediaSource.EXTERNAL = "EXTERNAL"
    ntg.StreamDevice = SimpleNamespace(MICROPHONE="MIC")
    ntg.FrameData = object
    mic, speaker = MagicMock(), MagicMock()
    monkeypatch.setattr(mod.sd, "query_devices", lambda: [])
    monkeypatch.setattr(mod.sd, "RawInputStream", mic)
    monkeypatch.setattr(mod.sd, "RawOutputStream", speaker)
    rtc = harness.webrtc
    rtc.send_external_frame = AsyncMock()
    await harness.svc._apply_audio_devices(rtc, 42)
    assert mic.call_args.kwargs["blocksize"] == speaker.call_args.kwargs["blocksize"] == 480
    samples = array("h", range(960)).tobytes()
    for chunk in (samples[:960], samples[960:]):
        mic.call_args.kwargs["callback"](chunk, 480, None, None)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert b"".join(c.args[2] for c in rtc.send_external_frame.await_args_list) == samples

    def receive(*levels):
        frames = [SimpleNamespace(data=array("h", [v] * 480).tobytes()) for v in levels]
        harness.svc._on_webrtc_frames(42, "PLAYBACK", "MIC", frames)

    output = bytearray(960)
    play = speaker.call_args.kwargs["callback"]
    receive(1000, 3000)
    play(output, 480, None, None)
    assert not any(output)
    receive(-500)
    for expected in (2000, -500):
        play(output, 480, None, None)
        assert array("h", output) == array("h", [expected] * 480)


@pytest.mark.asyncio
async def test_hold_preserves_mute_and_unjoined_groups_do_not_block_calls(harness):
    from nvgram.core.events import GroupCallUpdated

    await harness.bus.publish(GroupCallUpdated(555, {"chat_id": 10}))
    assert not harness.svc.group_calls
    cid = await harness.svc.start_call(PEER_USER_ID)
    harness.svc.set_muted(cid, True)
    await harness.svc.hold_call(cid)
    await harness.svc.switch_call(cid)
    assert harness.svc.calls[cid].is_muted


@pytest.mark.asyncio
async def test_failed_group_connection_releases_session(harness):
    _FakeWebRTC.fail_on = "connect"
    with pytest.raises(RuntimeError):
        await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    assert not harness.svc.group_calls
    assert "stop" in harness.webrtc.names()
    assert harness.transport.only("leaveGroupCall")["group_call_id"] == GROUP_CALL_ID


@pytest.mark.asyncio
async def test_rejected_group_exit_still_stops_local_audio(harness):
    from nvgram.core.tdlib_gateway import TDLibError

    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    harness.transport.overrides["endGroupCall"] = {
        "@type": "error", "code": 403, "message": "CHAT_ADMIN_REQUIRED"
    }
    with pytest.raises(TDLibError):
        await harness.svc.end_group_call(GROUP_CALL_ID)
    assert GROUP_CALL_ID not in harness.svc.group_calls
    assert ("stop", (GROUP_CHAT_ID,)) in harness.webrtc.ops
    assert any("Local audio stopped" in text for text in harness.announcements)


@pytest.mark.asyncio
async def test_late_ready_after_close_does_not_reopen_microphone(harness):
    await harness.svc.start_call(PEER_USER_ID)
    await harness.svc.hang_up(CALL_ID)
    await harness.call_ready()
    await harness.svc.hang_up(CALL_ID)
    assert CALL_ID not in harness.svc.calls
    assert "create_p2p_call" not in harness.webrtc.names()
    assert harness.transport.only("discardCall")["call_id"] == CALL_ID


@pytest.mark.asyncio
async def test_group_unmute_denial_preserves_local_mute(harness):
    from nvgram.core.tdlib_gateway import TDLibError

    await harness.svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    harness.transport.overrides["toggleGroupCallParticipantIsMuted"] = {
        "@type": "error", "code": 403, "message": "CHAT_ADMIN_REQUIRED"
    }
    with pytest.raises(TDLibError):
        await harness.svc.toggle_group_call_mute(GROUP_CALL_ID, False)
    assert harness.svc.group_calls[GROUP_CALL_ID].is_muted
    assert "unmute" not in harness.webrtc.names()


@pytest.mark.asyncio
async def test_call_history_cursor_and_missed_filter(harness):
    await harness.svc.history("cursor", True)
    req = harness.transport.only("searchCallMessages")
    assert req["only_missed"] and req["offset"] == "cursor" and req["limit"] == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["createCall", "acceptCall"])
async def test_failed_handoff_restores_muted_call(harness, operation):
    from nvgram.core.tdlib_gateway import TDLibError

    svc = harness.svc
    first = await svc.start_call(PEER_USER_ID)
    await harness.call_ready(call_id=first)
    svc.set_muted(first, True)
    harness.transport.overrides[operation] = {"@type":"error","code":403,"message":"DENIED"}
    with pytest.raises(TDLibError):
        if operation == "createCall":
            await svc.start_call(1000)
        else:
            await svc.accept_call(999)
    assert svc.active_call_id == first and not svc.calls[first].is_held
    assert svc.calls[first].is_muted


@pytest.mark.asyncio
async def test_group_invite_and_volume(harness):
    from array import array

    svc = harness.svc
    await svc.join_group_call(GROUP_CHAT_ID, GROUP_CALL_ID)
    await svc.invite_voice_chat(GROUP_CALL_ID, 42)
    assert harness.transport.only("inviteVideoChatParticipants")["user_ids"] == [42]
    session = svc.group_calls[GROUP_CALL_ID]
    svc._handle_group_call_participant({"group_call_id": GROUP_CALL_ID, "participant": {
        "participant_id":{"@type":"messageSenderUser","user_id":42}, "audio_source_id":-1, "order":"1"}})
    await svc.set_participant_volume(GROUP_CALL_ID, next(iter(session.participants)), 200)
    io = call_service_mod._AudioIO(mic_queue=asyncio.Queue(), group=session)
    svc._audio_io[GROUP_CHAT_ID] = io
    frame = SimpleNamespace(ssrc=0xffffffff, data=array("h",[20000,-20000]).tobytes())
    svc._on_webrtc_frames(GROUP_CHAT_ID, "PLAYBACK", "MIC", [frame])
    assert array("h",io.play_buf).tolist() == [32767,-32768]


@pytest.mark.asyncio
async def test_standalone_group_call_migration_passes_invite_link_and_uses_get_group_call(harness):
    svc = harness.svc
    cid = await svc.start_call(PEER_USER_ID)
    await harness.call_ready(call_id=cid)

    harness.transport.overrides["createGroupCall"] = {
        "@type": "groupCallInfo",
        "group_call_id": 777,
        "join_payload": '{"transport":{}}',
    }
    harness.transport.overrides["getGroupCall"] = {
        "@type": "groupCall",
        "id": 777,
        "invite_link": "https://t.me/+GroupCallInvite123",
    }

    local_key, gc_id = await svc.migrate_call_to_group(cid, [999])
    assert gc_id == 777
    assert svc.group_calls[gc_id].is_standalone is True

    # discardCall must carry the group call invite_link so official Telegram upgrades seamlessly
    discard_req = harness.transport.only("discardCall")
    assert discard_req["call_id"] == cid
    assert discard_req["invite_link"] == "https://t.me/+GroupCallInvite123"

    # Subsequent get_group_call_invite_link and invite_voice_chat must work on standalone calls
    assert await svc.get_group_call_invite_link(gc_id) == "https://t.me/+GroupCallInvite123"
    await svc.invite_voice_chat(gc_id, 1001)
    invited_uids = [
        r["user_id"]
        for r in harness.transport.sent
        if r.get("@type") == "inviteGroupCallParticipant"
    ]
    assert invited_uids == [PEER_USER_ID, 999, 1001]
