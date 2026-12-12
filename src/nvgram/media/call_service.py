"""1-on-1 P2P Audio, Group Audio, and Multi-Call manager bridging TDLib and ntgcalls WebRTC."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Any

import ntgcalls

from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    CallStateChanged,
    GroupCallParticipantsUpdated,
    GroupCallUpdated,
    TDLibUpdateEvent,
)
from nvgram.core.tdlib_gateway import TDLibGateway

logger = logging.getLogger(__name__)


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

    @staticmethod
    def list_audio_devices() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Return (microphones, speakers) as lists of (display_name, metadata_id)."""
        try:
            devs = ntgcalls.NTgCalls.get_media_devices()
            mics = [(d.name, d.metadata) for d in devs.microphone]
            spks = [(d.name, d.metadata) for d in devs.speaker]
            return mics, spks
        except Exception:
            return [], []

    async def set_audio_devices_async(self, mic_metadata: str, speaker_metadata: str) -> None:
        """Select microphone and speaker devices for WebRTC audio calls."""
        self._selected_mic = mic_metadata
        self._selected_speaker = speaker_metadata
        if self._webrtc is not None and self.active_call_id in self.calls:
            uid = self.calls[self.active_call_id].user_id
            try:
                await self._apply_audio_devices(self._webrtc, uid)
            except Exception:
                logger.debug("Failed to hot-swap audio device", exc_info=True)

    def set_audio_devices(self, mic_metadata: str, speaker_metadata: str) -> None:
        self._selected_mic = mic_metadata
        self._selected_speaker = speaker_metadata
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.set_audio_devices_async(mic_metadata, speaker_metadata))
        except RuntimeError:
            pass

    async def _apply_audio_devices(self, webrtc: ntgcalls.NTgCalls, user_id: int) -> None:
        mics, spks = self.list_audio_devices()
        mic_id = self._selected_mic or (mics[0][1] if mics else "")
        spk_id = self._selected_speaker or (spks[0][1] if spks else "")
        if mic_id:
            await webrtc.set_stream_sources(
                user_id,
                ntgcalls.StreamMode.CAPTURE,
                ntgcalls.MediaDescription(
                    microphone=ntgcalls.AudioDescription(
                        ntgcalls.MediaSource.DEVICE, 48000, 1, mic_id, True
                    ),
                    speaker=None,
                    camera=None,
                    screen=None,
                ),
            )
        if spk_id:
            await webrtc.set_stream_sources(
                user_id,
                ntgcalls.StreamMode.PLAYBACK,
                ntgcalls.MediaDescription(
                    microphone=None,
                    speaker=ntgcalls.AudioDescription(
                        ntgcalls.MediaSource.DEVICE, 48000, 1, spk_id, True
                    ),
                    camera=None,
                    screen=None,
                ),
            )

    def _ensure_webrtc(self) -> ntgcalls.NTgCalls:
        if self._webrtc is None:
            self._webrtc = ntgcalls.NTgCalls()
            self._webrtc.on_signaling_data(self._on_webrtc_signaling)
        return self._webrtc

    def _on_webrtc_signaling(self, user_id: int, data: bytes) -> None:
        call_id = next((s.call_id for s in self.calls.values() if s.user_id == user_id), None)
        if call_id is None:
            return
        b64 = base64.b64encode(data).decode("ascii")
        self._gateway.send({"@type": "sendCallSignalingData", "call_id": call_id, "data": b64})

    # --- 1-on-1 & Multi-Call API (Audio-Focused) ---

    async def start_call(self, user_id: int, *, is_video: bool = False) -> int:
        """Initiate an outgoing 1-on-1 P2P audio call, holding any active call."""
        if self.active_call_id is not None:
            await self.hold_call(self.active_call_id)
        proto = self._tdlib_protocol()
        res = await self._gateway.request(
            {
                "@type": "createCall",
                "user_id": user_id,
                "protocol": proto,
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
        if call_id in self.calls:
            self.calls[call_id].is_held = False
        self.active_call_id = call_id

    def _tdlib_protocol(self) -> dict[str, Any]:
        versions = ["11.0.0", "10.0.0", "9.0.0", "5.0.0"]
        try:
            proto = ntgcalls.NTgCalls.get_protocol()
            if hasattr(proto, "library_versions") and proto.library_versions:
                versions = list(proto.library_versions)
        except Exception:
            pass
        return {
            "@type": "callProtocol",
            "udp_p2p": True,
            "udp_reflector": True,
            "min_layer": 65,
            "max_layer": 92,
            "library_versions": versions,
        }

    async def hold_call(self, call_id: int) -> None:
        """Place an active call on hold (multi-call support)."""
        session = self.calls.get(call_id)
        if session is None:
            return
        session.is_held = True
        session.is_muted = True
        if self._webrtc is not None:
            try:
                await self._webrtc.mute(session.user_id)
            except Exception:
                pass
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
            try:
                await self._webrtc.unmute(sess.user_id)
            except Exception:
                pass
        self.active_call_id = target_call_id

    async def hang_up(self, call_id: int, *, duration: int = 0) -> None:
        """End a 1-on-1 call and tear down its WebRTC session."""
        sess = self.calls.pop(call_id, None)
        if sess is not None and self._webrtc is not None:
            try:
                await self._webrtc.stop(sess.user_id)
            except Exception:
                pass
        await self._gateway.request(
            {
                "@type": "discardCall",
                "call_id": call_id,
                "is_disconnected": False,
                "duration": duration,
                "is_video": False,
                "connection_id": 0,
            }
        )
        if self.active_call_id == call_id:
            held = next((cid for cid, s in self.calls.items() if s.is_held), None)
            self.active_call_id = held
            if held is not None:
                self.calls[held].is_held = False

    def set_muted(self, call_id: int, muted: bool) -> None:
        if call_id in self.calls:
            sess = self.calls[call_id]
            sess.is_muted = muted
            if self._webrtc is not None:
                try:
                    loop = asyncio.get_running_loop()
                    coro = self._webrtc.mute(sess.user_id) if muted else self._webrtc.unmute(sess.user_id)
                    loop.create_task(coro)
                except Exception:
                    pass

    # --- Group Calls API ---

    async def create_group_call(self, chat_id: int, title: str = "") -> int:
        res = await self._gateway.request(
            {
                "@type": "createVideoChat",
                "chat_id": chat_id,
                "title": title,
                "start_date": 0,
                "is_rtmp_stream": False,
            }
        )
        gc_id = int(res["group_call_id"])
        self.group_calls[gc_id] = GroupCallSession(group_call_id=gc_id, chat_id=chat_id)
        return gc_id

    async def join_group_call(self, chat_id: int, group_call_id: int) -> None:
        """Join an active group voice chat via TDLib + ntgcalls WebRTC."""
        if group_call_id not in self.group_calls:
            self.group_calls[group_call_id] = GroupCallSession(
                group_call_id=group_call_id, chat_id=chat_id
            )
        payload_json = ""
        try:
            webrtc = self._ensure_webrtc()
            payload_json = await webrtc.create_call(chat_id)
            await self._apply_audio_devices(webrtc, chat_id)
        except Exception:
            logger.debug("ntgcalls group call setup skipped/unavailable", exc_info=True)

        res = await self._gateway.request(
            {
                "@type": "joinGroupCall",
                "group_call_id": group_call_id,
                "payload": payload_json or "{}",
                "is_muted": True,
                "is_my_video_enabled": False,
            }
        )
        join_response = str(res.get("text", ""))
        if join_response and self._webrtc is not None:
            try:
                await self._webrtc.connect_call(chat_id, join_response)
            except Exception:
                logger.debug("ntgcalls connect_call failed", exc_info=True)

    async def toggle_group_call_mute(self, group_call_id: int, muted: bool) -> None:
        if group_call_id in self.group_calls:
            sess = self.group_calls[group_call_id]
            sess.is_muted = muted
            if self._webrtc is not None and sess.chat_id:
                try:
                    if muted:
                        await self._webrtc.mute(sess.chat_id)
                    else:
                        await self._webrtc.unmute(sess.chat_id)
                except Exception:
                    pass
        await self._gateway.request(
            {
                "@type": "toggleGroupCallIsMyVideoPaused",
                "group_call_id": group_call_id,
                "is_paused": muted,
            }
        )

    async def raise_hand(self, group_call_id: int) -> None:
        await self._gateway.request(
            {
                "@type": "toggleGroupCallParticipantIsHandRaised",
                "group_call_id": group_call_id,
                "is_hand_raised": True,
            }
        )

    async def end_group_call(self, group_call_id: int) -> None:
        await self._gateway.request(
            {"@type": "endGroupCall", "group_call_id": group_call_id}
        )
        self.group_calls.pop(group_call_id, None)

    async def leave_group_call(self, group_call_id: int) -> None:
        sess = self.group_calls.pop(group_call_id, None)
        if sess is not None and self._webrtc is not None and sess.chat_id:
            try:
                await self._webrtc.stop(sess.chat_id)
            except Exception:
                pass
        await self._gateway.request(
            {"@type": "leaveGroupCall", "group_call_id": group_call_id}
        )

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
        elif event.state in ("callStateDiscarded", "callStateError"):
            if self._webrtc is not None:
                try:
                    await self._webrtc.stop(session.user_id)
                except Exception:
                    pass
            self.calls.pop(event.call_id, None)
            if self.active_call_id == event.call_id:
                self.active_call_id = None

    async def _on_group_call(self, event: GroupCallUpdated) -> None:
        gc_id = event.group_call_id
        if gc_id not in self.group_calls:
            self.group_calls[gc_id] = GroupCallSession(group_call_id=gc_id, chat_id=0)

    async def _on_tdlib_update(self, event: TDLibUpdateEvent) -> None:
        if event.update_type == "updateCall":
            call = event.data.get("call", {})
            state_obj = call.get("state", {})
            if state_obj.get("@type") == "callStateReady":
                await self._start_p2p_media(call, state_obj)
        elif event.update_type == "updateNewCallSignalingData":
            call_id = int(event.data.get("call_id", 0))
            sess = self.calls.get(call_id)
            if sess is not None and self._webrtc is not None:
                raw = base64.b64decode(event.data.get("data", ""))
                try:
                    await self._webrtc.send_signaling_data(sess.user_id, raw)
                except Exception:
                    logger.debug("Failed to forward signaling data to ntgcalls", exc_info=True)
        elif event.update_type == "updateGroupCallParticipant":
            gc_id = int(event.data.get("group_call_id", 0))
            participant = event.data.get("participant", {})
            if gc_id in self.group_calls and participant:
                pid = hash(str(participant.get("participant_id", "")))
                self.group_calls[gc_id].participants[pid] = participant
                await self._bus.publish(GroupCallParticipantsUpdated(group_call_id=gc_id))

    async def _start_p2p_media(self, call: dict[str, Any], state_obj: dict[str, Any]) -> None:
        user_id = int(call["user_id"])
        is_outgoing = bool(call.get("is_outgoing", False))
        try:
            webrtc = self._ensure_webrtc()
            await webrtc.create_p2p_call(user_id)
            await self._apply_audio_devices(webrtc, user_id)
            enc_key = base64.b64decode(state_obj.get("encryption_key", ""))
            await webrtc.skip_exchange(user_id, enc_key, is_outgoing)

            servers = []
            for s in state_obj.get("servers", ()):
                stype = s.get("type", {})
                if stype.get("@type") == "callServerTypeTelegramReflector":
                    peer_tag = base64.b64decode(stype.get("peer_tag", ""))
                    servers.append(
                        ntgcalls.RTCServer(
                            int(s.get("id", 0)),
                            str(s.get("ip_address", "")),
                            str(s.get("ipv6_address", "")),
                            int(s.get("port", 0)),
                            None,
                            None,
                            False,
                            False,
                            bool(stype.get("is_tcp", False)),
                            peer_tag,
                        )
                    )
                elif stype.get("@type") == "callServerTypeWebrtc":
                    servers.append(
                        ntgcalls.RTCServer(
                            int(s.get("id", 0)),
                            str(s.get("ip_address", "")),
                            str(s.get("ipv6_address", "")),
                            int(s.get("port", 0)),
                            str(stype.get("username", "")),
                            str(stype.get("password", "")),
                            bool(stype.get("supports_turn", False)),
                            bool(stype.get("supports_stun", False)),
                            False,
                            None,
                        )
                    )
            versions = list(state_obj.get("protocol", {}).get("library_versions", ["11.0.0"]))
            allow_p2p = bool(state_obj.get("allow_p2p", True))
            custom_params = state_obj.get("custom_parameters") or None
            await webrtc.connect_p2p(user_id, servers, versions, allow_p2p, custom_params)
        except Exception:
            logger.exception("Failed to start P2P WebRTC audio media for user %s", user_id)
