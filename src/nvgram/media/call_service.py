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
from contextlib import asynccontextmanager
import base64
import json
import logging
import threading
import time
from array import array
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import ntgcalls
import sounddevice as sd

from nvgram.media.denoise import LEVELS, RATE, SAMPLES, NoiseFilter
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
_AUDIO_SAMPLE_RATE = RATE
_AUDIO_CHANNELS = 1
_AUDIO_FRAME_SAMPLES = SAMPLES  # ntgcalls AudioStreamer consumes exactly 10 ms
_MAX_PLAYBACK_BUF_BYTES = _AUDIO_FRAME_SAMPLES * 2 * 12  # 120 ms of signed PCM16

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
    muted_before_hold: bool = False
    emojis: tuple[str, ...] = ()
    started_at: float = field(default_factory=time.monotonic)
    connected_at: float | None = None
    media_started: bool = False
    media_starting: bool = False
    webrtc_state: str = ""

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
    is_standalone: bool = False
    invite_link: str = ""
    participants: dict[int, dict[str, Any]] = field(default_factory=dict)
    gains: dict[int, int] = field(default_factory=dict)
    hand_raised: bool = False


@dataclass(slots=True)
class _AudioIO:
    """Live sounddevice capture/playback streams bridged to ntgcalls EXTERNAL."""

    mic_queue: asyncio.Queue[bytes]
    owner: CallSession | None = None
    group: GroupCallSession | None = None
    play_buf: bytearray = field(default_factory=bytearray)
    play_lock: threading.Lock = field(default_factory=threading.Lock)
    mic_stream: Any = None
    spk_stream: Any = None
    mic_task: asyncio.Task[None] | None = None
    tx_filter: NoiseFilter = field(default_factory=lambda: NoiseFilter(0))
    rx_filter: NoiseFilter = field(default_factory=lambda: NoiseFilter(0))
    mic_peak: int = 0
    rx_peak: int = 0
    capture_drops: int = 0
    underruns: int = 0
    playback_drops: int = 0
    primed: bool = False
    logged_tx: bool = False
    logged_rx: bool = False


class CallService:
    """Manages 1-on-1 P2P audio calls, group voice chats, and multi-call hold/switch."""

    def __init__(self, gateway: TDLibGateway, bus: EventBus) -> None:
        self._gateway = gateway
        self._bus = bus
        self.calls: dict[int, CallSession] = {}
        self.active_call_id: int | None = None
        self._ended_ids: deque[int] = deque(maxlen=64)
        self.group_calls: dict[int, GroupCallSession] = {}
        self._webrtc: ntgcalls.NTgCalls | None = None
        self._selected_mic: str = ""
        self._selected_speaker: str = ""
        self._own_user_id: int | None = None
        self.noise_levels = (0, 0)
        self._audio_io: dict[int, _AudioIO] = {}
        # Signaling that arrived from Telegram before ntgcalls had a call object
        # for that user; flushed into ntgcalls as soon as the P2P session exists.
        self._pending_inbound: dict[int, list[bytes]] = {}
        self._unsubs = [
            # Only raw TDLib updates own sessions. WebRTC also emits UI state events.
            self._bus.subscribe(GroupCallUpdated, self._on_group_call, weak=False),
            self._bus.subscribe(TDLibUpdateEvent, self._on_tdlib_update, weak=False),
        ]

    def close(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for key in list(self._audio_io):
            self._stop_audio_io(key)
        self._webrtc = None
        self.calls.clear()
        self.group_calls.clear()
        self._pending_inbound.clear()

    # --- Device handling ---

    @property
    def selected_devices(self) -> tuple[str, str]:
        return self._selected_mic, self._selected_speaker

    def set_noise_levels(self, microphone: int, speaker: int) -> None:
        """Replace filters atomically per direction, outside the device callbacks."""
        self.noise_levels = (microphone, speaker)
        for io in self._audio_io.copy().values():
            if io.tx_filter.level != microphone:
                io.tx_filter = NoiseFilter(microphone)
            if io.rx_filter.level != speaker:
                io.rx_filter = NoiseFilter(speaker)

    def diagnostics(self) -> str:
        lines = []
        for io in self._audio_io.copy().values():
            lines.append(
                f"Mic filter {LEVELS[io.tx_filter.level]}, incoming filter {LEVELS[io.rx_filter.level]}. "
                f"Last frame peaks, microphone {io.mic_peak}%, incoming {io.rx_peak}%. "
                f"Mic drops {io.capture_drops}, playback underruns {io.underruns}, "
                f"playback drops {io.playback_drops}."
            )
        return " ".join(lines) or "No active call audio."

    async def history(self, offset: str = "", only_missed: bool = False) -> dict[str, Any]:
        return await self._gateway.request({
            "@type": "searchCallMessages", "offset": offset, "limit": 50, "only_missed": only_missed
        })

    @staticmethod
    def list_audio_devices() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Return (microphones, speakers) as lists of (display_name, metadata_id)."""
        try:
            if hasattr(ntgcalls.MediaSource, "EXTERNAL"):
                devices = sd.query_devices()
                def choices(direction: str) -> list[tuple[str, str]]:
                    return [("System default", "")] + [
                        (str(dev["name"]), f"sd:{idx}")
                        for idx, dev in enumerate(devices)
                        if dev[f"max_{direction}_channels"] > 0
                    ]
                return choices("input"), choices("output")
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
        keys = [sess.user_id for sess in self.calls.values() if sess.media_started]
        keys.extend(sess.chat_id for sess in self.group_calls.values() if sess.chat_id)
        for key in keys:
            await self._apply_audio_devices(self._webrtc, key)

    def set_audio_devices(self, mic_metadata: str, speaker_metadata: str) -> None:
        """Thread-safe device switch, callable from the UI thread."""
        self._selected_mic = mic_metadata
        self._selected_speaker = speaker_metadata
        self._submit(self.set_audio_devices_async(mic_metadata, speaker_metadata))

    @staticmethod
    def _resolve_sd_device(metadata: str, known: list[tuple[str, str]], *, is_input: bool) -> int | None:
        """Map an ntgcalls device metadata string to a sounddevice index, or None for system default."""
        if not metadata:
            return None
        if metadata.startswith("sd:") and any(meta == metadata for _, meta in known):
            return int(metadata[3:])
        display = next((name for name, meta in known if meta == metadata), "")
        if not display:
            return None
        try:
            for idx, dev in enumerate(sd.query_devices()):
                ch_key = "max_input_channels" if is_input else "max_output_channels"
                if int(dev.get(ch_key, 0)) > 0 and display.lower() in str(dev.get("name", "")).lower():
                    return idx
        except Exception:
            logger.debug("sounddevice device lookup failed", exc_info=True)
        return None

    def _stop_audio_io(self, key: int) -> None:
        io = self._audio_io.pop(key, None)
        if io is None:
            return
        if io.mic_task is not None and not io.mic_task.done():
            io.mic_task.cancel()
        for stream in (io.mic_stream, io.spk_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    async def _mic_pump(self, webrtc: ntgcalls.NTgCalls, key: int, io: _AudioIO) -> None:
        """Forward 10ms microphone PCM frames from sounddevice to ntgcalls."""
        try:
            while key in self._audio_io and self._audio_io[key] is io:
                pcm = await io.mic_queue.get()
                io.mic_peak = max(map(abs, memoryview(pcm).cast("h")), default=0) * 100 // 32768
                try:
                    await webrtc.send_external_frame(
                        key,
                        ntgcalls.StreamDevice.MICROPHONE,
                        io.tx_filter.process(pcm),
                        ntgcalls.FrameData(),
                    )
                    if not io.logged_tx:
                        io.logged_tx = True
                        logger.info("Audio TX active for call key=%s (%d bytes/frame)", key, len(pcm))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    io.capture_drops += 1
                    logger.debug("send_external_frame failed for key=%s", key, exc_info=True)
                    await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            return

    def _on_webrtc_frames(self, key: int, mode: Any, device: Any, frames: list[Any]) -> None:
        """ntgcalls -> sounddevice speaker buffer. Runs on an ntgcalls thread."""
        if mode != ntgcalls.StreamMode.PLAYBACK:
            return
        io = self._audio_io.get(key)
        if io is None or not frames or (io.owner and io.owner.is_held):
            return
        # Each callback contains concurrent SSRCs for a single time slice.
        gains = io.group.gains if io.group else {}
        chunks = []
        for frame in frames:
            if not frame.data:
                continue
            gain = gains.get(int(getattr(frame, "ssrc", 0)) & 0xffffffff, 10000)
            if gain == 10000:
                chunks.append(frame.data)
            elif gain:
                samples = memoryview(frame.data).cast("h")
                chunks.append(array("h", (max(-32768, min(32767, x * gain // 10000))
                                          for x in samples)).tobytes())
        if not chunks:
            return
        data = chunks[0]
        if len(chunks) > 1:
            tracks = [array("h", chunk) for chunk in chunks]
            data = array("h", (sum(samples) // len(samples) for samples in zip(*tracks))).tobytes()
        io.rx_peak = max(map(abs, memoryview(data).cast("h")), default=0) * 100 // 32768
        data = io.rx_filter.process(data)
        with io.play_lock:
            io.play_buf.extend(data)
            if len(io.play_buf) > _MAX_PLAYBACK_BUF_BYTES:
                io.playback_drops += 1
                del io.play_buf[: len(io.play_buf) - _MAX_PLAYBACK_BUF_BYTES]
            if not io.logged_rx and io.play_buf:
                io.logged_rx = True
                logger.info("Audio RX active for call key=%s (%d bytes queued)", key, len(io.play_buf))

    async def _apply_audio_devices(
        self,
        webrtc: ntgcalls.NTgCalls,
        key: int,
        *,
        capture: bool = True,
        playback: bool = True,
    ) -> None:
        """Attach microphone and speaker streams via MediaSource.EXTERNAL + sounddevice."""
        # A window may close while native stream setup is awaiting WebRTC.
        owner = next((c for c in self.calls.values() if c.user_id == key), None)
        group = next((g for g in self.group_calls.values() if g.chat_id == key), None)
        if capture and playback:
            self._stop_audio_io(key)
        mics, spks = self.list_audio_devices()
        mic_id = self._selected_mic or (mics[0][1] if mics else "")
        spk_id = self._selected_speaker or (spks[0][1] if spks else "")
        logger.info(
            "Audio devices for call key=%s (capture=%s, playback=%s): mic=%r (available=%d), spk=%r (available=%d)",
            key,
            capture,
            playback,
            mic_id,
            len(mics),
            spk_id,
            len(spks),
        )

        source_type = getattr(ntgcalls.MediaSource, "EXTERNAL", ntgcalls.MediaSource.DEVICE)
        use_external = source_type != ntgcalls.MediaSource.DEVICE

        if capture:
            try:
                await webrtc.set_stream_sources(
                    key,
                    ntgcalls.StreamMode.CAPTURE,
                    ntgcalls.MediaDescription(
                        microphone=ntgcalls.AudioDescription(
                            source_type,
                            _AUDIO_SAMPLE_RATE,
                            _AUDIO_CHANNELS,
                            "" if use_external else mic_id,
                            not use_external,
                        ),
                        speaker=None,
                        camera=None,
                        screen=None,
                    ),
                )
            except Exception:
                logger.warning("Could not configure capture stream for key=%s", key, exc_info=True)

        if playback:
            try:
                # For MediaSource.EXTERNAL, ntgcalls routes remote audio to on_frames
                # when the playback sink is attached to `microphone`, not `speaker`.
                pb_desc = ntgcalls.AudioDescription(
                    source_type,
                    _AUDIO_SAMPLE_RATE,
                    _AUDIO_CHANNELS,
                    "" if use_external else spk_id,
                    not use_external,
                )
                await webrtc.set_stream_sources(
                    key,
                    ntgcalls.StreamMode.PLAYBACK,
                    ntgcalls.MediaDescription(
                        microphone=pb_desc if use_external else None,
                        speaker=None if use_external else pb_desc,
                        camera=None,
                        screen=None,
                    ),
                )
            except Exception:
                logger.warning("Could not configure playback stream for key=%s", key, exc_info=True)

        if not use_external:
            return
        if owner and self.calls.get(owner.call_id) is not owner:
            return
        if group and self.group_calls.get(group.group_call_id) is not group:
            return

        loop = asyncio.get_running_loop()
        io = self._audio_io.get(key)
        if io is None:
            io = _AudioIO(
                mic_queue=asyncio.Queue(maxsize=6),
                group=group, owner=owner,
                tx_filter=NoiseFilter(self.noise_levels[0]),
                rx_filter=NoiseFilter(self.noise_levels[1]),
            )
            self._audio_io[key] = io

        if playback and io.spk_stream is None:
            spk_dev = self._resolve_sd_device(self._selected_speaker, spks, is_input=False)

            def spk_cb(outdata: bytearray, frames: int, _t: Any, _status: Any) -> None:
                needed = frames * 2
                with io.play_lock:
                    if owner and owner.is_held:
                        io.play_buf.clear()
                        io.primed = False
                        outdata[:] = bytes(needed)
                        return
                    avail = len(io.play_buf)
                    # Prime two frames on startup or starvation to absorb callback jitter.
                    if not io.primed and avail < needed * 2:
                        outdata[:] = bytes(needed)
                        return
                    if avail < needed or _status:
                        io.underruns += 1
                    io.primed = avail >= needed
                    if io.primed:
                        outdata[:] = io.play_buf[:needed]
                        del io.play_buf[:needed]
                    elif avail > 0:
                        outdata[:avail] = io.play_buf
                        outdata[avail:] = b"\x00" * (needed - avail)
                        io.play_buf.clear()
                    else:
                        outdata[:] = b"\x00" * needed

            try:
                io.spk_stream = sd.RawOutputStream(
                    samplerate=_AUDIO_SAMPLE_RATE,
                    channels=_AUDIO_CHANNELS,
                    dtype="int16",
                    blocksize=_AUDIO_FRAME_SAMPLES,
                    device=spk_dev,
                    callback=spk_cb,
                )
                io.spk_stream.start()
            except Exception:
                logger.warning("Could not open sounddevice speaker stream", exc_info=True)
                await self._announce("Speaker unavailable. Select another output device.", True)

        if capture and io.mic_stream is None:
            mic_dev = self._resolve_sd_device(self._selected_mic, mics, is_input=True)

            def mic_cb(indata: Any, _frames: int, _t: Any, _status: Any) -> None:
                # Silence at capture too, including queued samples across mute transitions.
                muted = (owner and owner.is_muted) or (group and group.is_muted)
                chunk = bytes(len(indata)) if muted else bytes(indata)

                def _enqueue() -> None:
                    if _status or io.mic_queue.full():
                        io.capture_drops += 1
                    if io.mic_queue.full():
                        try:
                            io.mic_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        io.mic_queue.put_nowait(chunk)
                    except asyncio.QueueFull:
                        pass

                try:
                    loop.call_soon_threadsafe(_enqueue)
                except RuntimeError:
                    pass

            try:
                io.mic_stream = sd.RawInputStream(
                    samplerate=_AUDIO_SAMPLE_RATE,
                    channels=_AUDIO_CHANNELS,
                    dtype="int16",
                    blocksize=_AUDIO_FRAME_SAMPLES,
                    device=mic_dev,
                    callback=mic_cb,
                )
                io.mic_stream.start()
                io.mic_task = loop.create_task(self._mic_pump(webrtc, key, io))
            except Exception:
                logger.warning("Could not open sounddevice microphone stream", exc_info=True)
                await self._announce("Microphone unavailable. Select another input device.", True)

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
            if hasattr(self._webrtc, "on_frames"):
                self._webrtc.on_frames(self._on_webrtc_frames)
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
            logger.debug("Sending %d bytes of WebRTC signaling for call_id=%s", len(data), call_id)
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
        kind = getattr(info, "kind", None)
        name = getattr(state, "name", str(state))
        kind_name = getattr(kind, "name", str(kind))
        logger.info("WebRTC connection state for key=%s: %s (kind=%s)", key, name, kind_name)
        for sess in self.calls.copy().values():
            if sess.user_id == key:
                sess.webrtc_state = name
                if name == "CONNECTED" and sess.connected_at is None:
                    sess.connected_at = time.monotonic()
                self._bus.publish_soon(
                    CallStateChanged(
                        call_id=sess.call_id,
                        user_id=sess.user_id,
                        state=sess.state,
                        is_video=sess.is_video,
                        is_outgoing=sess.is_outgoing,
                        emojis=sess.emojis,
                    )
                )
        if name == "CONNECTED":
            self._bus.publish_soon(SpeechAnnounceRequested("Call connected.", False))
        elif name in ("FAILED", "TIMEOUT"):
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

    async def invite_voice_chat(self, group_call_id: int, user_id: int) -> None:
        session = self.group_calls.get(group_call_id)
        if session is None:
            raise ValueError("Voice chat has ended")
        if session.is_standalone:
            await self._gateway.request(
                {
                    "@type": "inviteGroupCallParticipant",
                    "group_call_id": group_call_id,
                    "user_id": user_id,
                    "is_video": False,
                }
            )
            return
        await self._gateway.request(
            {
                "@type": "inviteVideoChatParticipants",
                "group_call_id": group_call_id,
                "user_ids": [user_id],
            }
        )

    async def get_group_call_invite_link(self, group_call_id: int) -> str:
        session = self.group_calls.get(group_call_id)
        if session is None:
            raise ValueError("Voice chat has ended")
        if session.invite_link:
            return session.invite_link
        if session.is_standalone:
            res = await self._gateway.request(
                {"@type": "getGroupCall", "group_call_id": group_call_id}
            )
            link = str(res.get("invite_link", ""))
            if link:
                session.invite_link = link
            return link
        try:
            res = await self._gateway.request(
                {
                    "@type": "getVideoChatInviteLink",
                    "group_call_id": group_call_id,
                    "can_self_unmute": True,
                }
            )
            link = str(res.get("invite_link", ""))
        except Exception:
            res = await self._gateway.request(
                {"@type": "getGroupCall", "group_call_id": group_call_id}
            )
            link = str(res.get("invite_link", ""))
        if link:
            session.invite_link = link
        return link

    @asynccontextmanager
    async def _handoff(self, target=None):
        previous = self.active_call_id
        if previous == target:
            previous = None
        try:
            if previous is not None:
                await self.hold_call(previous)
            yield
        finally:
            if previous in self.calls and self.active_call_id is None:
                await self.switch_call(previous)

    async def start_call(self, user_id: int, *, is_video: bool = False) -> int:
        """Initiate an outgoing 1-on-1 P2P audio call, holding any active call."""
        if any(c.user_id == user_id and (c.is_held or c.call_id == self.active_call_id) for c in self.calls.copy().values()):
            raise ValueError("Already calling this person")
        async with self._handoff():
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
            if call_id in self._ended_ids:
                return call_id
            if call_id not in self.calls:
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
        async with self._handoff(call_id):
            await self._gateway.request(
                {
                    "@type": "acceptCall",
                    "call_id": call_id,
                    "protocol": self._tdlib_protocol(),
                }
            )
            session = self.calls.get(call_id)
            if session is None:
                return
            session.is_held = False
            session.is_muted = False
            self.active_call_id = call_id
            if self._webrtc is not None:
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
        if session.is_held:
            return
        session.muted_before_hold = session.is_muted
        session.is_held = True
        io = self._audio_io.get(session.user_id)
        if io:
            with io.play_lock:
                io.play_buf.clear()
                io.primed = False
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
        if sess.is_held:
            sess.is_muted = sess.muted_before_hold
        sess.is_held = False
        if self._webrtc is not None:
            await self._set_stream_mute(self._webrtc, sess.user_id, sess.is_muted)
        self.active_call_id = target_call_id

    async def hang_up(
        self, call_id: int, *, duration: int | None = None, invite_link: str = ""
    ) -> None:
        """End a 1-on-1 call and tear down its WebRTC session."""
        if call_id in self._ended_ids:
            return
        self._ended_ids.append(call_id)
        sess = self.calls.get(call_id)
        await self._teardown_call(call_id)
        await self._gateway.request(
            {
                "@type": "discardCall",
                "call_id": call_id,
                # True once media was up, so Telegram records a completed call
                # rather than a cancelled invite.
                "is_disconnected": bool(sess is not None and sess.connected_at is not None),
                "invite_link": invite_link,
                "duration": sess.duration_seconds if duration is None and sess else (duration or 0),
                "is_video": bool(sess.is_video) if sess is not None else False,
                "connection_id": 0,
            }
        )

    def set_muted(self, call_id: int, muted: bool) -> None:
        """Toggle our microphone for one call. Safe to call from the UI thread."""
        session = self.calls.get(call_id)
        if session is None:
            return
        if session.is_held:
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

    async def migrate_call_to_group(
        self, call_id: int, invite_user_ids: int | list[int], title: str = "Group Call"
    ) -> tuple[int, int]:
        """Migrate an active 1-on-1 call into a standalone TDLib group call without creating a group chat."""
        session = self.calls.get(call_id)
        if session is None:
            raise ValueError("Call is not active")
        targets = [invite_user_ids] if isinstance(invite_user_ids, int) else list(invite_user_ids)
        peer_uid = session.user_id
        local_key = -call_id if call_id > 0 else call_id - 1
        webrtc = self._ensure_webrtc()
        payload_json = await webrtc.create_call(local_key)
        audio_source_id = int(json.loads(payload_json)["ssrc"])
        await self._apply_audio_devices(webrtc, local_key)

        res = await self._gateway.request(
            {
                "@type": "createGroupCall",
                "join_parameters": {
                    "@type": "groupCallJoinParameters",
                    "audio_source_id": audio_source_id,
                    "payload": payload_json,
                    "is_muted": session.is_muted,
                    "is_my_video_enabled": False,
                },
            }
        )
        gc_id = int(res.get("group_call_id") or res.get("id") or 0)
        join_response = str(
            res.get("join_payload") or res.get("join_response_payload") or res.get("text") or ""
        )
        if not gc_id or not join_response:
            raise ValueError("Could not start standalone group call")

        self.group_calls[gc_id] = GroupCallSession(
            group_call_id=gc_id,
            chat_id=local_key,
            is_muted=session.is_muted,
            is_standalone=True,
            invite_link=str(res.get("invite_link") or ""),
        )
        try:
            await webrtc.connect(local_key, join_response, False)
        except Exception:
            await self._teardown_group_call(gc_id)
            raise

        invite_link = self.group_calls[gc_id].invite_link
        if not invite_link:
            try:
                invite_link = await self.get_group_call_invite_link(gc_id)
            except Exception:
                invite_link = ""

        for uid in dict.fromkeys([peer_uid, *targets]):
            await self._gateway.request(
                {
                    "@type": "inviteGroupCallParticipant",
                    "group_call_id": gc_id,
                    "user_id": uid,
                    "is_video": False,
                }
            )
        await self.hang_up(call_id, invite_link=invite_link)
        return local_key, gc_id

    async def join_group_call(self, chat_id: int, group_call_id: int) -> None:
        """Join an active group voice chat via TDLib + ntgcalls WebRTC."""
        session = self.group_calls.get(group_call_id)
        if session is None:
            session = GroupCallSession(group_call_id=group_call_id, chat_id=chat_id)
            self.group_calls[group_call_id] = session
        else:
            session.chat_id = chat_id

        try:
            await self._connect_group(session)
        except Exception:
            await self._teardown_group_call(group_call_id)
            await self._announce("Could not join the voice chat.", True)
            raise

    async def _connect_group(self, session: GroupCallSession) -> None:
        chat_id = session.chat_id
        group_call_id = session.group_call_id
        webrtc = self._ensure_webrtc()
        payload_json = await webrtc.create_call(chat_id)
        audio_source_id = int(json.loads(payload_json)["ssrc"])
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
        try:
            join_response = res.get("text")
            if not join_response:
                raise ValueError("Missing voice chat transport")
            await webrtc.connect(chat_id, join_response, False)
        except Exception:
            try:
                await self._gateway.request({"@type": "leaveGroupCall", "group_call_id": group_call_id})
            except Exception:
                logger.warning("Could not leave failed voice chat", exc_info=True)
            raise
        if session.is_muted:
            await self._set_stream_mute(webrtc, chat_id, True)
        await self._announce("Joined voice chat", True)
        try:
            await self.load_participants(group_call_id)
        except Exception:
            logger.warning("Participant list unavailable", exc_info=True)

    async def toggle_group_call_mute(self, group_call_id: int, muted: bool) -> None:
        session = self.group_calls.get(group_call_id)
        if session is None:
            return
        if muted:
            session.is_muted = True
            if self._webrtc is not None:
                await self._set_stream_mute(self._webrtc, session.chat_id, True)
        try:
            participant = await self._self_participant()
            if participant is None:
                raise RuntimeError("Cannot identify participant")
            await self._gateway.request({
                "@type": "toggleGroupCallParticipantIsMuted",
                "group_call_id": group_call_id,
                "participant_id": participant,
                "is_muted": muted,
            })
        except Exception:
            await self._announce("Could not change group mute. Microphone remains muted.", True)
            raise
        if not muted and self.group_calls.get(group_call_id) is session:
            if self._webrtc is not None:
                await self._webrtc.unmute(session.chat_id)
            session.is_muted = False
        await self._announce("Muted" if muted else "Unmuted", True)

    async def load_participants(self, group_call_id: int) -> None:
        await self._gateway.request({"@type": "loadGroupCallParticipants",
                                     "group_call_id": group_call_id, "limit": 100})

    async def set_participant_volume(self, group_call_id: int, key: int, percent: int) -> None:
        session = self.group_calls.get(group_call_id)
        p = session.participants.get(key) if session else None
        if not p or p.get("is_current_user") or not 1 <= percent <= 200:
            raise ValueError("Select another active participant and a volume from 1 to 200 percent.")
        await self._gateway.request({"@type": "setGroupCallParticipantVolumeLevel",
            "group_call_id": group_call_id, "participant_id": p["participant_id"],
            "volume_level": percent * 100})
        if key in session.participants:
            session.participants[key] = {**session.participants[key], "volume_level": percent * 100}
            self._refresh_gains(session)

    def _refresh_gains(self, session: GroupCallSession):
        # TDLib exposes signed 32-bit IDs while WebRTC uses unsigned SSRCs.
        session.gains = {
            int(p["audio_source_id"]) & 0xffffffff:
            (0 if p.get("is_muted_for_current_user") else int(p.get("volume_level", 10000)))
            for p in session.participants.values() if p.get("audio_source_id")
        }
        self._bus.publish_soon(GroupCallParticipantsUpdated(group_call_id=session.group_call_id))

    async def raise_hand(self, group_call_id: int, raised: bool = True) -> None:
        participant = await self._self_participant()
        if participant is None:
            raise RuntimeError("Cannot identify the current participant.")
        await self._gateway.request(
            {
                "@type": "toggleGroupCallParticipantIsHandRaised",
                "group_call_id": group_call_id,
                "participant_id": participant,
                "is_hand_raised": raised,
            }
        )
        if session := self.group_calls.get(group_call_id):
            session.hand_raised = raised

    async def end_group_call(self, group_call_id: int) -> None:
        await self._exit_group(group_call_id, "endGroupCall")

    async def leave_group_call(self, group_call_id: int) -> None:
        await self._exit_group(group_call_id, "leaveGroupCall")

    async def _exit_group(self, group_call_id: int, action: str) -> None:
        # Release capture locally even if Telegram is offline or denies admin rights.
        await self._teardown_group_call(group_call_id)
        try:
            await self._gateway.request({"@type": action, "group_call_id": group_call_id})
        except Exception:
            await self._announce("Local audio stopped. Telegram could not confirm the request.", True)
            raise

    async def _teardown_group_call(self, group_call_id: int) -> None:
        sess = self.group_calls.pop(group_call_id, None)
        if sess is not None and sess.chat_id:
            self._stop_audio_io(sess.chat_id)
        if sess is not None and self._webrtc is not None and sess.chat_id:
            try:
                await self._webrtc.stop(sess.chat_id)
            except Exception:
                logger.debug("ntgcalls stop failed for chat %s", sess.chat_id, exc_info=True)

    # --- Event & WebRTC Wiring ---

    async def _on_group_call(self, event: GroupCallUpdated) -> None:
        gc_id = event.group_call_id
        session = self.group_calls.get(gc_id)
        if session is None:
            # TDLib reports other chats too. Only local joins own media sessions.
            return
        data = event.data or {}
        if not session.chat_id and data.get("chat_id"):
            session.chat_id = int(data["chat_id"])
        if data.get("invite_link"):
            session.invite_link = str(data["invite_link"])

    async def _teardown_call(self, call_id: int) -> None:
        session = self.calls.pop(call_id, None)
        self._pending_inbound.pop(call_id, None)
        if session is not None:
            self._stop_audio_io(session.user_id)
        if session is not None and self._webrtc is not None:
            try:
                await self._webrtc.stop(session.user_id)
            except Exception:
                logger.debug("ntgcalls stop failed for %s", session.user_id, exc_info=True)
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
        detail = ""
        if state == "callStateDiscarded":
            reason = (state_obj.get("reason") or {}).get("@type", "")
            if reason:
                detail = f" reason={reason}"
        elif state == "callStateError":
            err = state_obj.get("error") or {}
            if err:
                detail = f" error={err.get('code')}:{err.get('message')}"
        logger.info(
            "TDLib updateCall: call_id=%s user_id=%s state=%s is_outgoing=%s%s",
            call_id,
            user_id,
            state,
            call.get("is_outgoing", False),
            detail,
        )

        if call_id in self._ended_ids:
            return
        session = self.calls.get(call_id)
        if state in _TERMINAL_STATES:
            self._ended_ids.append(call_id)
            if session is not None:
                await self._teardown_call(call_id)
            return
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
            logger.debug("Buffering %d signaling bytes for call_id=%s (media not started yet)", len(raw), call_id)
            self._pending_inbound.setdefault(call_id, []).append(raw)
            return
        try:
            logger.debug("Forwarding %d inbound signaling bytes to ntgcalls for user_id=%s", len(raw), session.user_id)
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
        if participant.get("order") in ("", "0"):
            session.participants.pop(hash(pid), None)
        else:
            session.participants[hash(pid)] = participant
        if participant.get("is_current_user"):
            session.hand_raised = bool(participant.get("is_hand_raised"))
        self._refresh_gains(session)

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
                logger.warning("Skipping unusable call server of type %s", kind)
        return servers

    async def _start_p2p_media(
        self, call: dict[str, Any], state_obj: dict[str, Any]
    ) -> None:
        call_id = int(call.get("id", 0))
        user_id = int(call["user_id"])
        is_outgoing = bool(call.get("is_outgoing", False))
        session = self.calls.get(call_id)
        if session is None or session.media_started or session.media_starting:
            return
        session.media_starting = True
        try:
            webrtc = self._ensure_webrtc()
            logger.info("Starting P2P WebRTC media: call_id=%s user_id=%s is_outgoing=%s", call_id, user_id, is_outgoing)
            await webrtc.create_p2p_call(user_id)
            if self.calls.get(call_id) is not session:
                return
            await self._apply_audio_devices(webrtc, user_id, capture=True, playback=False)
            encryption_key = base64.b64decode(state_obj.get("encryption_key", "") or "")
            if encryption_key:
                await webrtc.skip_exchange(user_id, encryption_key, is_outgoing)
            else:
                logger.warning("callStateReady carried no encryption key for %s", call_id)
            protocol = state_obj.get("protocol") or {}
            versions = [
                str(v) for v in (protocol.get("library_versions") or ["11.0.0"])
            ]
            servers = self._rtc_servers(state_obj)
            allow_p2p = bool(state_obj.get("allow_p2p", True))
            logger.info(
                "Connecting ntgcalls P2P: user_id=%s servers=%d allow_p2p=%s versions=%s",
                user_id,
                len(servers),
                allow_p2p,
                versions,
            )
            await webrtc.connect_p2p(
                user_id,
                servers,
                versions,
                allow_p2p,
                state_obj.get("custom_parameters") or None,
            )
            if self.calls.get(call_id) is not session:
                return
            logger.info("ntgcalls connect_p2p succeeded for call_id=%s user_id=%s", call_id, user_id)
            await self._apply_audio_devices(webrtc, user_id, capture=False, playback=True)
            session.media_starting = False
            session.media_started = True
            if session.is_muted:
                await self._set_stream_mute(webrtc, user_id, True)
            await self._flush_pending_signaling(call_id)
        except Exception:
            session.media_starting = False
            if self.calls.get(call_id) is not session:
                return
            logger.exception("Failed to start P2P WebRTC audio media for user %s", user_id)
            await self._announce("Call failed: could not start audio.", True)
            try:
                await self.hang_up(call_id)
            except Exception:
                logger.debug("Could not discard failed call %s", call_id, exc_info=True)
