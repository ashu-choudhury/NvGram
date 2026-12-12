"""1-on-1 P2P audio, group voice chats, and multi-call management bridging TDLib and ntgcalls.

TDLib owns the Telegram side of a call (call creation, key agreement, signaling
transport, group-call membership); ntgcalls owns the WebRTC side (media streams,
transport negotiation).  The two are glued together here:

* ``updateCall`` / ``callStateReady``  -> ntgcalls P2P call setup + ``connect_p2p``
* ``updateNewCallSignalingData``       -> ``NTgCalls.send_signaling_data``
* ``NTgCalls.on_signaling_data``       -> ``sendCallSignalingData``

Every TDLib request built here matches the field names in the official
``td_api.tl`` schema (TDLib 1.8.71); every ntgcalls call matches the ntgcalls
3.0.7 Python surface.  Request shapes are asserted by ``tests/test_call_service.py``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import ntgcalls

from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    CallStateChanged,
    GroupCallParticipantsUpdated,
    GroupCallUpdated,
    SpeechAnnounceRequested,
    TDLibUpdateEvent,
)
from nvgram.core.tdlib_gateway import TDLibGateway

logger = logging.getLogger(__name__)

# ntgcalls opens every audio stream at Telegram's native call rate (Opus, mono).
_AUDIO_SAMPLE_RATE = 48000
_AUDIO_CHANNELS = 1

# Call states in which TDLib has torn the call down on its side.
_TERMINAL_STATES = ("callStateDiscarded", "callStateError")


@dataclass(slots=True)
class CallSession:
    """Represents an active, pending, or held 1-on-1 P2P audio call."""

    call_id: int
    user_id: int
    is_video: bool
    is_outgoing: bool
    state: str = "callStatePending"
    is_muted: bool = False
    is_held: bool = False
    emojis: tuple[str, ...] = ()
    started_at: float = field(default_factory=time.monotonic)
    connected_at: float | None = None
    media_started: bool = False

    @property
    def duration_seconds(self) -> int:
        """Seconds since the media connection came up, for ``discardCall``."""
        if self.connected_at is None:
            return 0
        return max(0, int(time.monotonic() - self.connected_at))


@dataclass(slots=True)
class GroupCallSession:
    """Represents an active group voice chat."""

    group_call_id: int
    chat_id: int
    is_muted: bool = True
    participants: dict[int, dict[str, Any]] = field(default_factory=dict)


class CallService:
    """Manages 1-on-1 P2P audio calls, group voice chats, and multi-call hold/switch."""

    def __init__(self, gateway: TDLibGateway, bus: EventBus) -> None:
        self._gateway = gateway
        self._bus = bus
        self.calls: dict[int, CallSession] = {}
        self.active_call_id: int | None = None
        self.group_calls: dict[int, GroupCallSession] = {}
        self._webrtc: ntgcalls.NTgCalls | None = None
        self._selected_mic: str = ""
        self._selected_speaker: str = ""
        self._own_user_id: int | None = None
        # Signaling that arrived from Telegram before ntgcalls had a call object
        # for that user; flushed into ntgcalls as soon as the P2P session exists.
        self._pending_inbound: dict[int, list[bytes]] = {}
        self._unsubs = [
            self._bus.subscribe(CallStateChanged, self._on_call_state, weak=False),
            self._bus.subscribe(GroupCallUpdated, self._on_group_call, weak=False),
            self._bus.subscribe(TDLibUpdateEvent, self._on_tdlib_update, weak=False),
        ]

    def close(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._webrtc = None
        self.calls.clear()
        self.group_calls.clear()
        self._pending_inbound.clear()

    # --- Device handling ---

    @staticmethod
    def list_audio_devices() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Return (microphones, speakers) as lists of (display_name, metadata_id)."""
        try:
            devs = ntgcalls.NTgCalls.get_media_devices()
            mics = [(d.name, d.metadata) for d in devs.microphone]
            spks = [(d.name, d.metadata) for d in devs.speaker]
            return mics, spks
        except Exception:
            # No reachable sound server (headless box, PulseAudio/PipeWire down).
            logger.warning("Could not enumerate audio devices", exc_info=True)
            return [], []

    async def set_audio_devices_async(self, mic_metadata: str, speaker_metadata: str) -> None:
        """Select microphone and speaker devices for WebRTC audio calls."""
        self._selected_mic = mic_metadata
        self._selected_speaker = speaker_metadata
        if self._webrtc is None:
            return
        keys = [sess.user_id for sess in self.calls.values()]
        keys.extend(sess.chat_id for sess in self.group_calls.values() if sess.chat_id)
        for key in keys:
            await self._apply_audio_devices(self._webrtc, key)

    def set_audio_devices(self, mic_metadata: str, speaker_metadata: str) -> None:
        """Thread-safe device switch, callable from the UI thread."""
        self._selected_mic = mic_metadata
        self._selected_speaker = speaker_metadata
        self._submit(self.set_audio_devices_async(mic_metadata, speaker_metadata))

    async def _apply_audio_devices(self, webrtc: ntgcalls.NTgCalls, key: int) -> None:
        """Attach microphone and speaker streams to an existing call.

        Each stream is attached independently: a stale device id or a sound
        server that went away must never abort the call setup, which is what
        left calls connecting with no audio at all.
        """
        mics, spks = self.list_audio_devices()
        mic_id = self._selected_mic or (mics[0][1] if mics else "")
        spk_id = self._selected_speaker or (spks[0][1] if spks else "")

        if mic_id:
            try:
                await webrtc.set_stream_sources(
                    key,
                    ntgcalls.StreamMode.CAPTURE,
                    ntgcalls.MediaDescription(
                        microphone=ntgcalls.AudioDescription(
                            ntgcalls.MediaSource.DEVICE,
                            _AUDIO_SAMPLE_RATE,
                            _AUDIO_CHANNELS,
                            mic_id,
                            True,
                        ),
                        speaker=None,
                        camera=None,
                        screen=None,
                    ),
                )
            except Exception:
                logger.warning("Could not open microphone %r", mic_id, exc_info=True)
        else:
            logger.warning("No microphone available: outgoing audio will be silent")

        if spk_id:
            try:
                await webrtc.set_stream_sources(
                    key,
                    ntgcalls.StreamMode.PLAYBACK,
                    ntgcalls.MediaDescription(
                        microphone=None,
                        speaker=ntgcalls.AudioDescription(
                            ntgcalls.MediaSource.DEVICE,
                            _AUDIO_SAMPLE_RATE,
                            _AUDIO_CHANNELS,
                            spk_id,
                            True,
                        ),
                        camera=None,
                        screen=None,
                    ),
                )
            except Exception:
                logger.warning("Could not open speaker %r", spk_id, exc_info=True)

    # --- Infrastructure ---

    def _submit(self, coro: Any) -> None:
        """Run a coroutine on the service loop from any thread (UI or native)."""
        loop = self._bus.loop
        if loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(coro, loop)
            return
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            logger.debug("Dropped call task: no running event loop")
            if hasattr(coro, "close"):
                coro.close()

    async def _announce(self, text: str, interrupt: bool = False) -> None:
        await self._bus.publish(SpeechAnnounceRequested(text, interrupt))

    def _ensure_webrtc(self) -> ntgcalls.NTgCalls:
        if self._webrtc is None:
            self._webrtc = ntgcalls.NTgCalls()
            self._webrtc.on_signaling_data(self._on_webrtc_signaling)
            self._webrtc.on_connection_change(self._on_connection_change)
        return self._webrtc

    def _on_webrtc_signaling(self, user_id: int, data: bytes) -> None:
        """ntgcalls -> TDLib. Runs on an ntgcalls thread, so it must not await."""
        call_id = next(
            (s.call_id for s in self.calls.values() if s.user_id == user_id),
            None,
        )
        if call_id is None:
            logger.debug("Dropping signaling for unknown user %s", user_id)
            return
        # ntgcalls only emits signaling once its call object exists, which is
        # also the point where TDLib accepts signaling for this call.
        try:
            self._gateway.send(
                {
                    "@type": "sendCallSignalingData",
                    "call_id": call_id,
                    "data": base64.b64encode(data).decode("ascii"),
                }
            )
        except Exception:
            logger.warning("Failed to forward call signaling to TDLib", exc_info=True)

    def _on_connection_change(self, key: int, info: Any) -> None:
        """ntgcalls -> bus. Runs on an ntgcalls thread."""
        state = getattr(info, "state", None)
        name = getattr(state, "name", str(state))
        logger.debug("WebRTC connection for %s: %s", key, name)
        if name in ("FAILED", "TIMEOUT"):
            self._bus.publish_soon(
                SpeechAnnounceRequested("Call connection failed.", True)
            )

    async def _flush_pending_signaling(self, call_id: int) -> None:
        """Hand the peer's early SDP offers to ntgcalls once it can take them."""
        buffered = self._pending_inbound.pop(call_id, [])
        session = self.calls.get(call_id)
        if session is None or self._webrtc is None:
            return
        for data in buffered:
            try:
                await self._webrtc.send_signaling_data(session.user_id, data)
            except Exception:
                logger.warning("Failed to flush buffered call signaling", exc_info=True)

    async def _own_user(self) -> int | None:
        """The signed-in user's id, used for our own group-call participant."""
        if self._own_user_id is None:
            try:
                me = await self._gateway.request({"@type": "getMe"})
                self._own_user_id = int(me["id"])
            except Exception:
                logger.debug("getMe failed while resolving own user id", exc_info=True)
                return None
        return self._own_user_id

    async def _self_participant(self) -> dict[str, Any] | None:
        user_id = await self._own_user()
        if user_id is None:
            return None
        return {"@type": "messageSenderUser", "user_id": user_id}

    # --- 1-on-1 & Multi-Call API (Audio-Focused) ---

    async def start_call(self, user_id: int, *, is_video: bool = False) -> int:
        """Initiate an outgoing 1-on-1 P2P audio call, holding any active call."""
        if self.active_call_id is not None:
            await self.hold_call(self.active_call_id)
        # NVGram places audio calls only: asking TDLib for a video call without
        # ever publishing camera streams would show the peer a broken video call.
        res = await self._gateway.request(
            {
                "@type": "createCall",
                "user_id": user_id,
                "protocol": self._tdlib_protocol(),
                "is_video": False,
            }
        )
        call_id = int(res["id"])
        self.calls[call_id] = CallSession(
            call_id=call_id,
            user_id=user_id,
            is_video=False,
            is_outgoing=True,
        )
        self.active_call_id = call_id
        return call_id

    async def accept_call(self, call_id: int) -> None:
        """Accept an incoming audio call, automatically holding any active call."""
        if self.active_call_id is not None and self.active_call_id != call_id:
            await self.hold_call(self.active_call_id)
        await self._gateway.request(
            {
                "@type": "acceptCall",
                "call_id": call_id,
                "protocol": self._tdlib_protocol(),
            }
        )
        session = self.calls.get(call_id)
        if session is not None:
            session.is_held = False
            session.is_muted = False
        self.active_call_id = call_id
        if session is not None and self._webrtc is not None:
            await self._set_stream_mute(self._webrtc, session.user_id, False)

    def _tdlib_protocol(self) -> dict[str, Any]:
        """TDLib ``callProtocol`` built from what this ntgcalls build supports."""
        min_layer, max_layer = 65, 92
        versions: list[str] = []
        try:
            proto = ntgcalls.NTgCalls.get_protocol()
            min_layer = int(getattr(proto, "min_layer", min_layer) or min_layer)
            max_layer = int(getattr(proto, "max_layer", max_layer) or max_layer)
            versions = [str(v) for v in (getattr(proto, "library_versions", ()) or ())]
        except Exception:
            logger.debug("ntgcalls.get_protocol() unavailable", exc_info=True)
        if not versions:
            versions = ["11.0.0"]
        return {
            "@type": "callProtocol",
            "udp_p2p": True,
            "udp_reflector": True,
            "min_layer": min_layer,
            "max_layer": max_layer,
            "library_versions": versions,
        }

    async def _set_stream_mute(
        self, webrtc: ntgcalls.NTgCalls, key: int, muted: bool
    ) -> None:
        try:
            if muted:
                await webrtc.mute(key)
            else:
                await webrtc.unmute(key)
        except Exception:
            logger.debug("Could not change stream mute state for %s", key, exc_info=True)

    async def hold_call(self, call_id: int) -> None:
        """Place an active call on hold (multi-call support)."""
        session = self.calls.get(call_id)
        if session is None:
            return
        session.is_held = True
        session.is_muted = True
        if self._webrtc is not None:
            await self._set_stream_mute(self._webrtc, session.user_id, True)
        if self.active_call_id == call_id:
            self.active_call_id = None

    async def switch_call(self, target_call_id: int) -> None:
        """Switch active focus to another call, holding the current one."""
        if target_call_id not in self.calls:
            return
        if self.active_call_id is not None and self.active_call_id != target_call_id:
            await self.hold_call(self.active_call_id)
        sess = self.calls[target_call_id]
        sess.is_held = False
        sess.is_muted = False
        if self._webrtc is not None:
            await self._set_stream_mute(self._webrtc, sess.user_id, False)
        self.active_call_id = target_call_id

    async def hang_up(self, call_id: int, *, duration: int | None = None) -> None:
        """End a 1-on-1 call and tear down its WebRTC session."""
        sess = self.calls.pop(call_id, None)
        self._pending_inbound.pop(call_id, None)
        if sess is not None and self._webrtc is not None:
            try:
                await self._webrtc.stop(sess.user_id)
            except Exception:
                logger.debug("ntgcalls stop failed for %s", sess.user_id, exc_info=True)
        await self._gateway.request(
            {
                "@type": "discardCall",
                "call_id": call_id,
                # True once media was up, so Telegram records a completed call
                # rather than a cancelled invite.
                "is_disconnected": bool(sess is not None and sess.connected_at is not None),
                "invite_link": "",
                "duration": sess.duration_seconds if duration is None and sess else (duration or 0),
                "is_video": bool(sess.is_video) if sess is not None else False,
                "connection_id": 0,
            }
        )
        if self.active_call_id == call_id:
            held = next((cid for cid, s in self.calls.items() if s.is_held), None)
            self.active_call_id = held
            if held is not None:
                await self.switch_call(held)

    def set_muted(self, call_id: int, muted: bool) -> None:
        """Toggle our microphone for one call. Safe to call from the UI thread."""
        session = self.calls.get(call_id)
        if session is None:
            return
        session.is_muted = muted
        if self._webrtc is not None:
            self._submit(self._set_stream_mute(self._webrtc, session.user_id, muted))

    # --- Group Calls API ---

    async def create_group_call(self, chat_id: int, title: str = "") -> int:
        """Create a video chat (voice chat) bound to a chat."""
        res = await self._gateway.request(
            {
                "@type": "createVideoChat",
                "chat_id": chat_id,
                "title": title,
                "start_date": 0,
                "is_rtmp_stream": False,
            }
        )
        # createVideoChat returns groupCallId{id}.
        gc_id = int(res["id"])
        self.group_calls[gc_id] = GroupCallSession(group_call_id=gc_id, chat_id=chat_id)
        return gc_id

    async def start_group_call(self, chat_id: int, title: str = "") -> int:
        """Create a voice chat for a chat and join it, returning its id."""
        gc_id = await self.create_group_call(chat_id, title)
        await self.join_group_call(chat_id, gc_id)
        return gc_id

    async def join_group_call(self, chat_id: int, group_call_id: int) -> None:
        """Join an active group voice chat via TDLib + ntgcalls WebRTC."""
        session = self.group_calls.get(group_call_id)
        if session is None:
            session = GroupCallSession(group_call_id=group_call_id, chat_id=chat_id)
            self.group_calls[group_call_id] = session
        else:
            session.chat_id = chat_id

        webrtc = self._ensure_webrtc()
        # 1. Ask ntgcalls for our join payload (local SDP offer + our SSRC).
        payload_json = ""
        audio_source_id = 0
        try:
            payload_json = await webrtc.create_call(chat_id)
            audio_source_id = int(json.loads(payload_json).get("ssrc", 0) or 0)
        except Exception:
            logger.warning("ntgcalls could not build a group call payload", exc_info=True)
        await self._apply_audio_devices(webrtc, chat_id)

        # 2. Hand the payload to Telegram and get the server transport back.
        res = await self._gateway.request(
            {
                "@type": "joinVideoChat",
                "group_call_id": group_call_id,
                # None joins as the current user.
                "participant_id": None,
                "join_parameters": {
                    "@type": "groupCallJoinParameters",
                    "audio_source_id": audio_source_id,
                    "payload": payload_json,
                    "is_muted": session.is_muted,
                    "is_my_video_enabled": False,
                },
                "invite_hash": "",
            }
        )
        join_response = str(res.get("text", "") or "")
        if not join_response:
            logger.warning("joinVideoChat returned no payload for %s", group_call_id)
            return

        # 3. Complete the WebRTC handshake with the server transport.
        try:
            await webrtc.connect(chat_id, join_response, False)
        except Exception:
            logger.exception("ntgcalls could not connect the group call")
            await self._announce("Could not connect to the voice chat.", True)
            return
        if session.is_muted:
            await self._set_stream_mute(webrtc, chat_id, True)
        await self._announce("Joined voice chat", True)

    async def toggle_group_call_mute(self, group_call_id: int, muted: bool) -> None:
        session = self.group_calls.get(group_call_id)
        if session is None:
            return
        session.is_muted = muted
        if self._webrtc is not None and session.chat_id:
            await self._set_stream_mute(self._webrtc, session.chat_id, muted)
        participant = await self._self_participant()
        if participant is None:
            logger.warning("Cannot toggle voice chat mute without our own user id")
            return
        await self._gateway.request(
            {
                "@type": "toggleGroupCallParticipantIsMuted",
                "group_call_id": group_call_id,
                "participant_id": participant,
                "is_muted": muted,
            }
        )

    async def raise_hand(self, group_call_id: int) -> None:
        participant = await self._self_participant()
        if participant is None:
            logger.warning("Cannot raise hand without our own user id")
            return
        await self._gateway.request(
            {
                "@type": "toggleGroupCallParticipantIsHandRaised",
                "group_call_id": group_call_id,
                "participant_id": participant,
                "is_hand_raised": True,
            }
        )

    async def end_group_call(self, group_call_id: int) -> None:
        await self._gateway.request(
            {"@type": "endGroupCall", "group_call_id": group_call_id}
        )
        await self._teardown_group_call(group_call_id)

    async def leave_group_call(self, group_call_id: int) -> None:
        await self._gateway.request(
            {"@type": "leaveGroupCall", "group_call_id": group_call_id}
        )
        await self._teardown_group_call(group_call_id)

    async def _teardown_group_call(self, group_call_id: int) -> None:
        sess = self.group_calls.pop(group_call_id, None)
        if sess is not None and self._webrtc is not None and sess.chat_id:
            try:
                await self._webrtc.stop(sess.chat_id)
            except Exception:
                logger.debug("ntgcalls stop failed for chat %s", sess.chat_id, exc_info=True)

    # --- Event & WebRTC Wiring ---

    async def _on_call_state(self, event: CallStateChanged) -> None:
        session = self.calls.get(event.call_id)
        if session is None:
            session = CallSession(
                call_id=event.call_id,
                user_id=event.user_id,
                is_video=event.is_video,
                is_outgoing=event.is_outgoing,
                state=event.state,
                emojis=event.emojis,
            )
            self.calls[event.call_id] = session
        else:
            session.state = event.state
            if event.emojis:
                session.emojis = event.emojis

        if event.state == "callStateReady":
            self._ensure_webrtc()
        elif event.state in _TERMINAL_STATES:
            await self._teardown_call(event.call_id, session)

    async def _on_group_call(self, event: GroupCallUpdated) -> None:
        gc_id = event.group_call_id
        session = self.group_calls.get(gc_id)
        if session is None:
            self.group_calls[gc_id] = GroupCallSession(group_call_id=gc_id, chat_id=0)
            return
        data = event.data or {}
        if not session.chat_id and data.get("chat_id"):
            session.chat_id = int(data["chat_id"])

    async def _teardown_call(self, call_id: int, session: CallSession | None = None) -> None:
        session = session or self.calls.pop(call_id, None)
        self._pending_inbound.pop(call_id, None)
        if session is not None and self._webrtc is not None:
            try:
                await self._webrtc.stop(session.user_id)
            except Exception:
                logger.debug("ntgcalls stop failed for %s", session.user_id, exc_info=True)
        self.calls.pop(call_id, None)
        if self.active_call_id == call_id:
            self.active_call_id = None
            held = next((cid for cid, s in self.calls.items() if s.is_held), None)
            if held is not None:
                await self.switch_call(held)

    async def _on_tdlib_update(self, event: TDLibUpdateEvent) -> None:
        if event.update_type == "updateCall":
            await self._handle_update_call(event.data.get("call", {}))
        elif event.update_type == "updateNewCallSignalingData":
            await self._handle_call_signaling(event.data)
        elif event.update_type == "updateGroupCallParticipant":
            self._handle_group_call_participant(event.data)

    async def _handle_update_call(self, call: dict[str, Any]) -> None:
        call_id = int(call.get("id", 0))
        user_id = int(call.get("user_id", 0))
        state_obj = call.get("state", {})
        state = str(state_obj.get("@type", ""))

        session = self.calls.get(call_id)
        if session is None:
            session = CallSession(
                call_id=call_id,
                user_id=user_id,
                is_video=bool(call.get("is_video", False)),
                is_outgoing=bool(call.get("is_outgoing", False)),
            )
            self.calls[call_id] = session
        session.state = state
        emojis = tuple(str(e) for e in state_obj.get("emojis", ()) or ())
        if emojis:
            session.emojis = emojis

        if state == "callStateReady":
            await self._start_p2p_media(call, state_obj)
        elif state in _TERMINAL_STATES:
            await self._teardown_call(call_id, session)

    async def _handle_call_signaling(self, data: dict[str, Any]) -> None:
        call_id = int(data.get("call_id", 0))
        session = self.calls.get(call_id)
        if session is None:
            logger.debug("Signaling for unknown call %s", call_id)
            return
        raw = base64.b64decode(data.get("data", "") or "")
        if self._webrtc is None or not session.media_started:
            # The peer negotiated faster than we did; keep it until ntgcalls has
            # a call object, otherwise the SDP offer is lost and the call hangs.
            self._pending_inbound.setdefault(call_id, []).append(raw)
            return
        try:
            await self._webrtc.send_signaling_data(session.user_id, raw)
        except Exception:
            logger.warning("Failed to hand signaling to ntgcalls", exc_info=True)

    def _handle_group_call_participant(self, data: dict[str, Any]) -> None:
        gc_id = int(data.get("group_call_id", 0))
        participant = data.get("participant", {})
        session = self.group_calls.get(gc_id)
        if session is None or not participant:
            return
        pid = json.dumps(participant.get("participant_id", {}), sort_keys=True)
        session.participants[hash(pid)] = participant
        self._bus.publish_soon(GroupCallParticipantsUpdated(group_call_id=gc_id))

    @staticmethod
    def _rtc_servers(state_obj: dict[str, Any]) -> list[Any]:
        servers: list[Any] = []
        for server in state_obj.get("servers", ()) or ():
            stype = server.get("type", {})
            kind = stype.get("@type")
            try:
                if kind == "callServerTypeTelegramReflector":
                    peer_tag = base64.b64decode(stype.get("peer_tag", "") or "")
                    servers.append(
                        ntgcalls.RTCServer(
                            int(server.get("id", 0)),
                            str(server.get("ip_address", "")),
                            str(server.get("ipv6_address", "")),
                            int(server.get("port", 0)),
                            None,
                            None,
                            False,
                            False,
                            bool(stype.get("is_tcp", False)),
                            peer_tag or None,
                        )
                    )
                elif kind == "callServerTypeWebrtc":
                    servers.append(
                        ntgcalls.RTCServer(
                            int(server.get("id", 0)),
                            str(server.get("ip_address", "")),
                            str(server.get("ipv6_address", "")),
                            int(server.get("port", 0)),
                            str(stype.get("username", "")),
                            str(stype.get("password", "")),
                            bool(stype.get("supports_turn", False)),
                            bool(stype.get("supports_stun", False)),
                            False,
                            None,
                        )
                    )
            except Exception:
                logger.warning("Skipping unusable call server %r", server, exc_info=True)
        return servers

    async def _start_p2p_media(
        self, call: dict[str, Any], state_obj: dict[str, Any]
    ) -> None:
        call_id = int(call.get("id", 0))
        user_id = int(call["user_id"])
        is_outgoing = bool(call.get("is_outgoing", False))
        session = self.calls.get(call_id)
        if session is not None and session.media_started:
            return
        try:
            webrtc = self._ensure_webrtc()
            await webrtc.create_p2p_call(user_id)
            await self._apply_audio_devices(webrtc, user_id)
            encryption_key = base64.b64decode(state_obj.get("encryption_key", "") or "")
            if encryption_key:
                await webrtc.skip_exchange(user_id, encryption_key, is_outgoing)
            else:
                logger.warning("callStateReady carried no encryption key for %s", call_id)
            protocol = state_obj.get("protocol") or {}
            versions = [
                str(v) for v in (protocol.get("library_versions") or ["11.0.0"])
            ]
            await webrtc.connect_p2p(
                user_id,
                self._rtc_servers(state_obj),
                versions,
                bool(state_obj.get("allow_p2p", True)),
                state_obj.get("custom_parameters") or None,
            )
            if session is not None:
                session.media_started = True
                session.connected_at = time.monotonic()
                if session.is_muted:
                    await self._set_stream_mute(webrtc, user_id, True)
            await self._flush_pending_signaling(call_id)
        except Exception:
            logger.exception("Failed to start P2P WebRTC audio media for user %s", user_id)
            await self._announce("Call failed: could not start audio.", True)
            try:
                await self.hang_up(call_id)
            except Exception:
                logger.debug("Could not discard failed call %s", call_id, exc_info=True)
