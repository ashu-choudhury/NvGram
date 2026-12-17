"""Non-blocking audio service for earcons, voice recording, and resumable media playback."""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any

import sounddevice as sd

from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    CallStateChanged,
    FileDownloadProgress,
    MessageSendSucceeded,
    NewMessageReceived,
    PlaybackStateChanged,
)

logger = logging.getLogger(__name__)


class AudioService:
    """Reacts to events with earcons, voice recording, and resumable playback."""

    def __init__(
        self,
        bus: EventBus,
        *,
        earcons_enabled: bool = True,
        client: Any = None,
        preferences: Any = None,
    ) -> None:
        self._bus = bus
        self.earcons_enabled = earcons_enabled
        self._client = client
        self._preferences = preferences
        self._started_at: float = time.time()
        self._last_msg_sound_at: float = 0.0
        self._recording_stream: sd.RawInputStream | None = None
        self._recorded_chunks: list[bytes] = []
        self._record_start: float = 0.0
        self._sample_rate = 48000

        # Playback state (supports pause, exact-frame resume, and progressive streaming)
        self._play_lock = threading.Lock()
        self._play_stream: sd.RawOutputStream | None = None
        self._play_pcm: bytearray = bytearray()
        self._play_offset: int = 0
        self._play_msg_id: int | None = None
        self._play_state: str = "stopped"  # "playing" | "paused" | "stopped"
        self._decode_finished: bool = True
        self._stream_stop_event = threading.Event()
        self._decode_proc: subprocess.Popen[bytes] | None = None
        self._file_progress: dict[int, FileDownloadProgress] = {}
        self.playback_speed: float = 1.0

        # Ringing loop state
        self._ready_calls: set[int] = set()
        self._ring_generation = 0
        self._ring_stream: sd.RawOutputStream | None = None
        self._ring_pcm: bytes = b""
        self._ring_offset: int = 0
        self._sounds_dir = Path(__file__).resolve().parent.parent / "assets" / "sounds"
        self._pcm_cache: dict[str, bytes] = {}

        self._unsubs = [
            self._bus.subscribe(NewMessageReceived, self._on_new_message, weak=False),
            self._bus.subscribe(MessageSendSucceeded, self._on_message_sent, weak=False),
            self._bus.subscribe(CallStateChanged, self._on_call_state, weak=False),
            self._bus.subscribe(FileDownloadProgress, self._on_file_progress, weak=False),
        ]

    def _on_file_progress(self, event: FileDownloadProgress) -> None:
        self._file_progress[event.file_id] = event

    @property
    def is_recording(self) -> bool:
        return self._recording_stream is not None

    @property
    def playing_message_id(self) -> int | None:
        return self._play_msg_id if self._play_state == "playing" else None

    def close(self) -> None:
        self.stop_ringing()
        self.stop_playback()
        if self._recording_stream is not None:
            try:
                self._recording_stream.stop()
                self._recording_stream.close()
            except Exception:
                pass
            self._recording_stream = None
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    # --- Resumable Playback (Voice / Audio / Video audio track) ---

    async def toggle_playback(self, message_id: int, file_path: str) -> str:
        """Play, pause, or resume a local media file. Returns new state ('playing'|'paused')."""
        return await self.toggle_streaming_playback(
            message_id,
            file_id=0,
            initial_path=file_path,
            is_completed=True,
        )

    async def toggle_streaming_playback(
        self,
        message_id: int,
        file_id: int,
        *,
        initial_path: str = "",
        is_completed: bool = False,
    ) -> str:
        """Play media progressively while TDLib downloads it in the background."""
        if self._play_msg_id == message_id:
            if self._play_state == "playing":
                self._pause_playback()
                return "paused"
            if self._play_state == "paused":
                self._resume_playback()
                return "playing"

        self.stop_playback()

        # Wait briefly for TDLib to create the file and buffer an initial chunk.
        path = initial_path
        completed = is_completed
        if not completed:
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                prog = self._file_progress.get(file_id)
                if prog is not None:
                    if prog.local_path:
                        path = prog.local_path
                    if prog.is_downloading_completed:
                        completed = True
                        break
                    if path and Path(path).is_file() and Path(path).stat().st_size >= 8192:
                        break
                elif path and Path(path).is_file() and Path(path).stat().st_size >= 8192:
                    break
                await asyncio.sleep(0.03)

        if not path or not Path(path).is_file():
            raise RuntimeError("Media file is not yet available on disk")

        self._stream_stop_event = threading.Event()
        with self._play_lock:
            self._play_pcm = bytearray()
            self._play_offset = 0
            self._play_msg_id = message_id
            self._decode_finished = False

        self._start_progressive_decode(path, file_id=file_id, is_completed=completed)

        # Wait just long enough for the first audio frames to decode (~0.1-1.5s)
        decode_deadline = time.monotonic() + 2.0
        while time.monotonic() < decode_deadline:
            with self._play_lock:
                ready = len(self._play_pcm) >= 4096 or self._decode_finished
            if ready:
                break
            await asyncio.sleep(0.02)

        with self._play_lock:
            has_audio = len(self._play_pcm) > 0
        if not has_audio:
            self.stop_playback()
            raise RuntimeError("Could not decode audio stream")

        self._resume_playback()
        return "playing"

    def _start_progressive_decode(
        self, file_path: str, *, file_id: int, is_completed: bool
    ) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            def _wav_worker() -> None:
                try:
                    if file_path.lower().endswith(".wav"):
                        with wave.open(file_path, "rb") as wf:
                            data = wf.readframes(wf.getnframes())
                        with self._play_lock:
                            self._play_pcm.extend(data)
                finally:
                    with self._play_lock:
                        self._decode_finished = True

            threading.Thread(target=_wav_worker, name="nvgram-wav-dec", daemon=True).start()
            return

        stop_ev = self._stream_stop_event
        if is_completed:
            proc = subprocess.Popen(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-i",
                    file_path,
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "pipe:1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        else:
            proc = subprocess.Popen(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-i",
                    "pipe:0",
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "pipe:1",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )

            def _feeder() -> None:
                assert proc.stdin is not None
                pos = 0
                try:
                    with open(file_path, "rb") as fp:
                        while not stop_ev.is_set():
                            fp.seek(pos)
                            chunk = fp.read(16384)
                            if chunk:
                                pos += len(chunk)
                                proc.stdin.write(chunk)
                                proc.stdin.flush()
                                continue
                            prog = self._file_progress.get(file_id)
                            done = bool(prog and prog.is_downloading_completed)
                            if done:
                                fp.seek(pos)
                                tail = fp.read()
                                if tail:
                                    proc.stdin.write(tail)
                                    proc.stdin.flush()
                                break
                            time.sleep(0.025)
                except OSError:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass

            threading.Thread(target=_feeder, name="nvgram-media-feed", daemon=True).start()

        self._decode_proc = proc

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                while not stop_ev.is_set():
                    chunk = proc.stdout.read(8192)
                    if not chunk:
                        break
                    with self._play_lock:
                        self._play_pcm.extend(chunk)
            except Exception:
                pass
            finally:
                with self._play_lock:
                    self._decode_finished = True
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        threading.Thread(target=_reader, name="nvgram-media-read", daemon=True).start()

    def _pause_playback(self) -> None:
        stream = self._play_stream
        self._play_stream = None
        self._play_state = "paused"
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        if self._play_msg_id is not None:
            self._bus.publish_soon(PlaybackStateChanged(self._play_msg_id, "paused"))

    def _resume_playback(self) -> None:
        if not self._play_pcm or self._play_msg_id is None:
            return
        msg_id = self._play_msg_id

        def callback(outdata: bytearray, frames: int, _t: Any, _status: Any) -> None:
            needed = frames * 2  # mono int16 = 2 bytes/frame
            with self._play_lock:
                chunk = bytes(self._play_pcm[self._play_offset : self._play_offset + needed])
                self._play_offset += len(chunk)
                finished = self._decode_finished and (self._play_offset >= len(self._play_pcm))
            if len(chunk) < needed:
                outdata[: len(chunk)] = chunk
                outdata[len(chunk) :] = b"\x00" * (needed - len(chunk))
            else:
                outdata[:] = chunk
            if finished:
                self._play_state = "stopped"
                self._bus.publish_soon(PlaybackStateChanged(msg_id, "stopped", natural_end=True))
                raise sd.CallbackStop()

        self._play_state = "playing"
        self._play_stream = sd.RawOutputStream(
            samplerate=int(48000 * self.playback_speed),
            channels=1,
            dtype="int16",
            callback=callback,
        )
        self._play_stream.start()
        self._bus.publish_soon(PlaybackStateChanged(msg_id, "playing"))

    def seek_relative(self, seconds: float) -> bool:
        """Seek forward or backward in the currently loaded audio buffer."""
        if not self._play_pcm or self._play_msg_id is None:
            return False
        delta = int(seconds * 48000) * 2
        with self._play_lock:
            new_off = max(0, min(len(self._play_pcm) - 2, self._play_offset + delta))
            self._play_offset = new_off - (new_off % 2)
        return True

    def cycle_playback_speed(self) -> float:
        """Cycle playback speed through 1.0x -> 1.25x -> 1.5x -> 2.0x -> 1.0x."""
        speeds = (1.0, 1.25, 1.5, 2.0)
        try:
            idx = speeds.index(self.playback_speed)
            self.playback_speed = speeds[(idx + 1) % len(speeds)]
        except ValueError:
            self.playback_speed = 1.0
        if self._play_state == "playing":
            self._pause_playback()
            self._resume_playback()
        return self.playback_speed

    def stop_playback(self) -> None:
        prev_id = self._play_msg_id
        self._stream_stop_event.set()
        proc = self._decode_proc
        self._decode_proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        stream = self._play_stream
        self._play_stream = None
        self._play_state = "stopped"
        self._play_msg_id = None
        with self._play_lock:
            self._play_offset = 0
            self._play_pcm = bytearray()
            self._decode_finished = True
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        if prev_id is not None:
            try:
                self._bus.publish_soon(PlaybackStateChanged(prev_id, "stopped"))
            except RuntimeError:
                pass

    @staticmethod
    def _decode_to_pcm_sync(file_path: str, sample_rate: int = 48000) -> bytes:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            res = subprocess.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-i",
                    file_path,
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ar",
                    str(sample_rate),
                    "-ac",
                    "1",
                    "pipe:1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode == 0 and res.stdout:
                return res.stdout
        if file_path.lower().endswith(".wav"):
            with wave.open(file_path, "rb") as wf:
                return wf.readframes(wf.getnframes())
        return b""

    # --- Voice Note Recording ---

    def start_recording(self) -> None:
        """Start capturing mono PCM audio from the default microphone."""
        if self._recording_stream is not None:
            return
        try:
            dev = sd.query_devices(kind="input")
            self._sample_rate = int(dev.get("default_samplerate", 48000))
        except Exception:
            self._sample_rate = 48000

        self._recorded_chunks = []
        self._record_start = time.monotonic()

        def callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            self._recorded_chunks.append(bytes(indata))

        self._recording_stream = sd.RawInputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="int16",
            callback=callback,
        )
        self._recording_stream.start()
        self.play_earcon("record_start")

    async def stop_recording(self) -> tuple[str, int]:
        """Stop recording and encode to OGG/Opus (or WAV fallback). Returns (path, duration_s)."""
        if self._recording_stream is None:
            raise RuntimeError("Not currently recording")
        stream = self._recording_stream
        self._recording_stream = None
        duration = max(1, int(round(time.monotonic() - self._record_start)))
        chunks = list(self._recorded_chunks)
        self._recorded_chunks.clear()

        await asyncio.to_thread(self._close_stream_sync, stream)
        if not chunks:
            raise RuntimeError("No audio captured from microphone")
        path = await asyncio.to_thread(self._encode_audio_sync, chunks, self._sample_rate)
        return path, duration

    @staticmethod
    def _close_stream_sync(stream: Any) -> None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    @staticmethod
    def _encode_audio_sync(chunks: list[bytes], sample_rate: int) -> str:
        tmp_dir = Path(tempfile.mkdtemp(prefix="nvgram_voice_"))
        wav_path = tmp_dir / "voice.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(b"".join(chunks))

        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            ogg_path = tmp_dir / "voice.ogg"
            res = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(wav_path),
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-c:a",
                    "libopus",
                    "-b:a",
                    "32k",
                    str(ogg_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode == 0 and ogg_path.exists():
                wav_path.unlink(missing_ok=True)
                return str(ogg_path)
        return str(wav_path)

    # --- Earcons & Official Telegram Call Sounds ---

    async def _load_sound_pcm(self, filename: str) -> bytes:
        if filename in self._pcm_cache:
            return self._pcm_cache[filename]
        path = self._sounds_dir / filename
        if not path.is_file():
            return b""
        pcm = await asyncio.to_thread(self._decode_to_pcm_sync, str(path), 48000)
        if pcm:
            self._pcm_cache[filename] = pcm
        return pcm

    async def play_sound(self, filename: str) -> None:
        pcm = await self._load_sound_pcm(filename)
        if not pcm:
            return
        await asyncio.to_thread(self._play_pcm_sync, pcm, 48000)

    @staticmethod
    def _play_pcm_sync(pcm: bytes, sample_rate: int = 48000) -> None:
        try:
            with sd.RawOutputStream(samplerate=sample_rate, channels=1, dtype="int16") as st:
                st.write(pcm)
        except Exception:
            logger.debug("Audio output unavailable for sound", exc_info=True)

    async def start_ringing(self, *, outgoing: bool) -> None:
        self.stop_ringing()
        generation = self._ring_generation
        fname = "call_outgoing.mp3" if outgoing else "call_incoming.mp3"
        pcm = await self._load_sound_pcm(fname)
        if not pcm or generation != self._ring_generation or not self.earcons_enabled:
            return
        self._ring_pcm = pcm
        self._ring_offset = 0

        def callback(outdata: bytearray, frames: int, _t: Any, _status: Any) -> None:
            needed = frames * 2
            buf = self._ring_pcm
            if not buf:
                outdata[:] = b"\x00" * needed
                return
            pos = self._ring_offset
            chunk = buf[pos : pos + needed]
            if len(chunk) < needed:
                rem = needed - len(chunk)
                chunk += buf[:rem]
                self._ring_offset = rem % len(buf)
            else:
                self._ring_offset = (pos + needed) % len(buf)
            outdata[:] = chunk[:needed]

        try:
            self._ring_stream = sd.RawOutputStream(
                samplerate=48000, channels=1, dtype="int16", callback=callback
            )
            self._ring_stream.start()
        except Exception:
            self._ring_stream = None

    def stop_ringing(self) -> None:
        self._ring_generation += 1
        stream = self._ring_stream
        self._ring_stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    async def _on_new_message(self, event: NewMessageReceived) -> None:
        if not self.earcons_enabled:
            return
        if self._preferences and time.time() < self._preferences.quiet_until:
            return
        msg = event.message
        if msg.get("is_outgoing", False):
            return
        # Ignore historical/unread messages synced at startup
        msg_date = int(msg.get("date", 0))
        if msg_date > 0 and msg_date < self._started_at - 10:
            return
        # Ignore muted chats
        if self._client is not None:
            chat = self._client.chats.get(event.chat_id, {})
            if int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0:
                return
        # Coalesce message bursts so only the most recent message plays a sound
        now = time.monotonic()
        if now - self._last_msg_sound_at < 1.5:
            return
        self._last_msg_sound_at = now

        pcm = await self._load_sound_pcm("msg_incoming.mp3")
        if pcm:
            await asyncio.to_thread(self._play_pcm_sync, pcm, 48000)
        else:
            await self.play_tone(freq_hz=880.0, duration_s=0.07)

    async def _on_message_sent(self, _event: MessageSendSucceeded) -> None:
        self.play_earcon("send")

    def play_earcon(self, kind: str) -> None:
        """Play a lightweight synthesized UI/action sound effect without blocking."""
        if not self.earcons_enabled:
            return
        patterns = {
            "send": ((520.0, 0.04), (780.0, 0.05)),
            "record_start": ((880.0, 0.045),),
            "record_discard": ((520.0, 0.045), (360.0, 0.055)),
            "delete": ((340.0, 0.04), (240.0, 0.05)),
        }
        notes = patterns.get(kind)
        if not notes:
            return
        threading.Thread(
            target=self._play_notes_sync,
            args=(notes,),
            name=f"nvgram-earcon-{kind}",
            daemon=True,
        ).start()

    @staticmethod
    def _play_notes_sync(
        notes: tuple[tuple[float, float], ...], sample_rate: int = 44100
    ) -> None:
        try:
            samples: list[float] = []
            for freq_hz, duration_s in notes:
                n_samples = max(1, int(sample_rate * duration_s))
                fade = min(n_samples, int(sample_rate * 0.008))
                for i in range(n_samples):
                    amp = 0.14
                    if i < fade:
                        amp *= i / fade
                    elif i >= n_samples - fade:
                        amp *= (n_samples - 1 - i) / fade
                    samples.append(amp * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
            sd.play(samples, samplerate=sample_rate, blocking=True)
        except Exception:
            logger.debug("Audio output unavailable for earcon", exc_info=True)

    async def _on_call_state(self, event: CallStateChanged) -> None:
        if event.state in ("callStateDiscarded", "callStateError"):
            self._ready_calls.discard(event.call_id)
        if not self.earcons_enabled:
            return
        match event.state:
            case "callStatePending" | "callStateExchangingKeys":
                if self._ring_stream is None:
                    await self.start_ringing(outgoing=event.is_outgoing)
            case "callStateReady":
                if event.call_id in self._ready_calls:
                    return
                self._ready_calls.add(event.call_id)
                self.stop_ringing()
                await self.play_sound("call_connect.mp3")
            case "callStateDiscarded" | "callStateError":
                self.stop_ringing()
                await self.play_sound("call_end.mp3")

    async def play_tone(self, freq_hz: float = 660.0, duration_s: float = 0.1) -> None:
        """Play a soft sine-wave earcon without blocking the asyncio loop."""
        try:
            await asyncio.to_thread(self._play_tone_sync, freq_hz, duration_s)
        except Exception:
            logger.debug("Audio output unavailable for tone", exc_info=True)

    @staticmethod
    def _play_tone_sync(freq_hz: float, duration_s: float, sample_rate: int = 44100) -> None:
        n_samples = max(1, int(sample_rate * duration_s))
        samples = [
            0.15 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate))
            for i in range(n_samples)
        ]
        fade = min(n_samples, int(sample_rate * 0.01))
        for i in range(fade):
            samples[n_samples - 1 - i] *= i / fade
        sd.play(samples, samplerate=sample_rate, blocking=True)

    @staticmethod
    def list_audio_devices() -> list[dict[str, Any]]:
        """Return available input/output audio devices for Settings UI."""
        try:
            return [dict(dev) for dev in sd.query_devices()]
        except Exception:
            return []
