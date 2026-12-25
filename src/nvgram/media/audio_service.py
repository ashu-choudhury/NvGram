"""Non-blocking audio service for earcons, voice recording, and resumable media playback."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from bisect import bisect_right
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: How long a single ffmpeg decode or encode may run before it is treated as a
#: failure. Without a bound, a malformed or truncated media file leaves the worker
#: thread blocked inside ffmpeg for as long as ffmpeg feels like staying there.
FFMPEG_DECODE_TIMEOUT_S = 120
FFMPEG_ENCODE_TIMEOUT_S = 120


def _ensure_portaudio_find_library() -> None:
    """Fallback for ctypes.util.find_library('portaudio') in stripped runtimes."""
    import ctypes.util
    import os
    import sys
    from pathlib import Path

    if ctypes.util.find_library("portaudio") is not None:
        return

    search_dirs: list[Path] = []
    if meipass := getattr(sys, "_MEIPASS", None):
        search_dirs.append(Path(meipass))
    for entry in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep):
        if entry:
            search_dirs.append(Path(entry))

    found: str | None = None
    for directory in search_dirs:
        for candidate in ("libportaudio.so.2", "libportaudio.so"):
            path = directory / candidate
            if path.is_file():
                found = str(path)
                break
        if found is not None:
            break

    if found is None:
        return

    orig_find_library = ctypes.util.find_library

    def _find_library_with_portaudio(name: str) -> str | None:
        result = orig_find_library(name)
        if result is None and name == "portaudio":
            return found
        return result

    ctypes.util.find_library = _find_library_with_portaudio


_ensure_portaudio_find_library()
import sounddevice as sd

from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    CallStateChanged,
    ConnectionStateChanged,
    FileDownloadProgress,
    MessageSendFailed,
    MessageSendSucceeded,
    NewMessageReceived,
    PlaybackStateChanged,
)
from nvgram.core.notifications import NotificationLimiter
from nvgram.media.mpris import MPRISService
from nvgram.media.native_player import NativePlayerBackend, create_native_player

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
        self._notif_limiter = NotificationLimiter(
            initial_state=str(getattr(client, "connection_state", "") or "")
        )
        self._recording_stream: sd.RawInputStream | None = None
        self._recorded_chunks: list[bytes] = []
        self._record_start: float = 0.0
        self._sample_rate = 48000

        # Playback state (supports pause, exact-frame resume, and progressive streaming)
        self._play_lock = threading.Lock()
        self._play_stream: sd.RawOutputStream | None = None
        self._play_chunks: list[bytes] = []
        self._chunk_starts: list[int] = []
        self._play_total_bytes: int = 0
        self._play_offset: int = 0
        self._cur_chunk_idx: int = 0
        self._cur_chunk_off: int = 0
        self._play_msg_id: int | None = None
        self._play_state: str = "stopped"  # "playing" | "paused" | "stopped"
        self._decode_finished: bool = True
        self._decode_ready_event = threading.Event()
        self._stream_stop_event = threading.Event()
        self._decode_proc: subprocess.Popen[bytes] | None = None
        self._file_progress: dict[int, FileDownloadProgress] = {}
        self.playback_speed: float = 1.0
        self.volume: float = 1.0
        self._play_title: str = ""
        self._play_artist: str = ""
        self._play_duration_hint: float = 0.0
        self._play_file_id: int = 0
        self._play_file_path: str = ""
        self._native_player: NativePlayerBackend | None = None
        self._mpris: MPRISService | None = None
        self._on_media_next: Callable[[], None] | None = None
        self._on_media_prev: Callable[[], None] | None = None
        self._on_media_raise: Callable[[], None] | None = None
        self._on_media_quit: Callable[[], None] | None = None

        # Ringing loop state
        self._ready_calls: set[int] = set()
        self._ring_generation = 0
        self._ring_stream: sd.RawOutputStream | None = None
        self._ring_pcm: bytes = b""
        self._ring_offset: int = 0
        self._sounds_dir = Path(__file__).resolve().parent.parent / "assets" / "sounds"
        self._pcm_cache: dict[str, bytes] = {}
        self._last_send_earcon_at: float = 0.0

        self._unsubs = [
            self._bus.subscribe(ConnectionStateChanged, self._on_connection_state, weak=False),
            self._bus.subscribe(NewMessageReceived, self._on_new_message, weak=False),
            self._bus.subscribe(MessageSendSucceeded, self._on_message_sent, weak=False),
            self._bus.subscribe(MessageSendFailed, self._on_message_send_failed, weak=False),
            self._bus.subscribe(CallStateChanged, self._on_call_state, weak=False),
            self._bus.subscribe(FileDownloadProgress, self._on_file_progress, weak=False),
        ]

    def _on_connection_state(self, event: ConnectionStateChanged) -> None:
        self._notif_limiter.on_connection_state(event.state)

    def _on_file_progress(self, event: FileDownloadProgress) -> None:
        self._file_progress[event.file_id] = event

    @property
    def is_recording(self) -> bool:
        return self._recording_stream is not None

    @property
    def _play_pcm(self) -> bytearray:
        """Compatibility view of decoded PCM chunks as a single bytearray."""
        with self._play_lock:
            return bytearray(b"".join(self._play_chunks))

    @_play_pcm.setter
    def _play_pcm(self, value: bytes | bytearray) -> None:
        raw = bytes(value)
        with self._play_lock:
            self._play_chunks = [raw] if raw else []
            self._chunk_starts = [0] if raw else []
            self._play_total_bytes = len(raw)
            self._play_offset = 0
            self._cur_chunk_idx = 0
            self._cur_chunk_off = 0

    @property
    def playing_message_id(self) -> int | None:
        return self._play_msg_id if self._play_state == "playing" else None

    @property
    def loaded_message_id(self) -> int | None:
        """Return the message ID currently loaded for playback (playing or paused)."""
        return self._play_msg_id if self._play_state in ("playing", "paused") else None

    def bind_media_controls(
        self,
        *,
        on_next: Callable[[], None] | None = None,
        on_previous: Callable[[], None] | None = None,
        on_raise: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        """Attach UI/OS media-key callbacks and register OS media session (MPRIS2 on Linux)."""
        self._on_media_next = on_next
        self._on_media_prev = on_previous
        self._on_media_raise = on_raise
        self._on_media_quit = on_quit
        if self._mpris is None:
            self._mpris = MPRISService(
                on_play=self.resume_playback,
                on_pause=self.pause_playback,
                on_play_pause=lambda: self.toggle_loaded_playback(),
                on_stop=self.stop_playback,
                on_next=lambda: self._on_media_next() if self._on_media_next else None,
                on_previous=lambda: self._on_media_prev() if self._on_media_prev else None,
                on_seek_relative=lambda sec: self.seek_relative(sec),
                on_set_position=lambda pos: self.seek_to(pos),
                on_set_volume=lambda vol: self.set_volume(vol),
                on_set_rate=lambda spd: self.set_playback_speed(spd),
                on_raise=on_raise,
                on_quit=on_quit,
                get_state=self._mpris_state_snapshot,
            )

    def _mpris_state_snapshot(self) -> dict[str, Any]:
        pos, dur = self.get_position_and_duration()
        status_map = {"playing": "Playing", "paused": "Paused", "stopped": "Stopped"}
        return {
            "status": status_map.get(self._play_state, "Stopped"),
            "message_id": self._play_msg_id or 0,
            "title": self._play_title or "NVGram Audio",
            "artist": self._play_artist,
            "duration": dur,
            "position": pos,
            "volume": self.volume,
            "speed": self.playback_speed,
        }

    def _emit_playback_state(
        self,
        msg_id: int,
        state: str,
        *,
        natural_end: bool = False,
        include_metadata: bool = False,
    ) -> None:
        pos, dur = self.get_position_and_duration()
        try:
            self._bus.publish_soon(
                PlaybackStateChanged(
                    msg_id,
                    state,
                    natural_end=natural_end,
                    title=self._play_title,
                    artist=self._play_artist,
                    duration_sec=dur,
                    position_sec=pos,
                    volume=self.volume,
                    speed=self.playback_speed,
                )
            )
        except RuntimeError:
            pass
        if self._mpris is not None:
            self._mpris.notify_changed(include_metadata=include_metadata)

    def pause_playback(self) -> None:
        if self._play_state == "playing":
            self._pause_playback()

    def resume_playback(self) -> None:
        if self._play_state == "paused":
            self._resume_playback()

    def toggle_loaded_playback(self) -> str | None:
        """Synchronously pause or resume the already-loaded message without async overhead."""
        if self._play_msg_id is None or self._play_state == "stopped":
            return None
        if self._play_state == "playing":
            self._pause_playback()
            return "paused"
        if self._play_state == "paused":
            self._resume_playback()
            return "playing"
        return None

    def close(self) -> None:
        self.stop_ringing()
        self.stop_playback()
        if self._native_player is not None:
            try:
                self._native_player.close()
            except Exception:
                pass
            self._native_player = None
        if self._mpris is not None:
            self._mpris.close()
            self._mpris = None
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
        title: str = "",
        artist: str = "",
        duration_hint: float = 0.0,
    ) -> str:
        """Play media progressively while TDLib downloads it in the background."""
        if self._play_msg_id == message_id:
            toggled = self.toggle_loaded_playback()
            if toggled is not None:
                return toggled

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
                    if path and Path(path).is_file() and Path(path).stat().st_size >= 16384:
                        break
                elif path and Path(path).is_file() and Path(path).stat().st_size >= 16384:
                    break
                await asyncio.sleep(0.03)

        if not path or not Path(path).is_file():
            raise RuntimeError("Media file is not yet available on disk")

        self._play_title = title or Path(path).name or "NVGram Audio"
        self._play_artist = artist
        self._play_duration_hint = max(0.0, float(duration_hint))
        self._play_file_id = file_id
        self._play_file_path = path

        # Prefer OS-native media backend (GStreamer playbin on Linux, MCI on Windows)
        if self._native_player is None:
            self._native_player = create_native_player()
        if self._native_player is not None:
            player = self._native_player

            def _on_native_eos() -> None:
                cur_id = self._play_msg_id
                if cur_id != message_id:
                    return
                prog = self._file_progress.get(self._play_file_id)
                if self._play_file_id and prog and not prog.is_downloading_completed:
                    # Progressive download hasn't finished yet; wait briefly and resume from current pos
                    pos = player.get_position()
                    for _ in range(40):
                        time.sleep(0.05)
                        if self._play_msg_id != message_id:
                            return
                        p2 = self._file_progress.get(self._play_file_id)
                        if p2 and p2.is_downloading_completed:
                            break
                    if self._play_msg_id == message_id:
                        player.load(self._play_file_path, volume=self.volume, speed=self.playback_speed)
                        player.seek(pos)
                        player.play()
                        return
                with self._play_lock:
                    self._play_state = "stopped"
                self._emit_playback_state(message_id, "stopped", natural_end=True)

            def _on_native_error(err_msg: str) -> None:
                logger.warning("Native player error: %s", err_msg)
                if self._play_msg_id == message_id:
                    with self._play_lock:
                        self._play_state = "stopped"
                    self._emit_playback_state(message_id, "stopped", natural_end=False)

            player.on_eos = _on_native_eos
            player.on_error = _on_native_error
            with self._play_lock:
                self._play_msg_id = message_id
                self._play_state = "playing"
            player.load(path, volume=self.volume, speed=self.playback_speed)
            player.play()
            self._emit_playback_state(message_id, "playing", include_metadata=True)
            return "playing"

        self._stream_stop_event = threading.Event()
        self._decode_ready_event = threading.Event()
        with self._play_lock:
            self._play_chunks = []
            self._chunk_starts = []
            self._play_total_bytes = 0
            self._play_offset = 0
            self._cur_chunk_idx = 0
            self._cur_chunk_off = 0
            self._play_msg_id = message_id
            self._decode_finished = False

        self._start_progressive_decode(path, file_id=file_id, is_completed=completed)

        # Wake immediately once the first audio frames (~4 KB) are decoded.
        await asyncio.to_thread(self._decode_ready_event.wait, 2.0)

        with self._play_lock:
            has_audio = self._play_total_bytes > 0
        if not has_audio:
            self.stop_playback()
            raise RuntimeError("Could not decode audio stream")

        self._resume_playback()
        return "playing"

    def _append_pcm_chunk(self, chunk: bytes) -> None:
        """Append an even-byte-aligned PCM chunk to the playback buffer."""
        if not chunk:
            return
        with self._play_lock:
            self._chunk_starts.append(self._play_total_bytes)
            self._play_chunks.append(chunk)
            self._play_total_bytes += len(chunk)
            if self._play_total_bytes >= 4096:
                self._decode_ready_event.set()

    def _read_pcm_into(self, outdata: memoryview, needed: int) -> tuple[int, bool]:
        """Copy up to *needed* bytes sequentially into *outdata* under _play_lock."""
        written = 0
        n_chunks = len(self._play_chunks)
        while written < needed and self._cur_chunk_idx < n_chunks:
            chunk = self._play_chunks[self._cur_chunk_idx]
            avail = len(chunk) - self._cur_chunk_off
            if avail <= 0:
                self._cur_chunk_idx += 1
                self._cur_chunk_off = 0
                continue
            take = min(needed - written, avail)
            outdata[written : written + take] = chunk[
                self._cur_chunk_off : self._cur_chunk_off + take
            ]
            written += take
            self._cur_chunk_off += take
            self._play_offset += take
            if self._cur_chunk_off >= len(chunk):
                self._cur_chunk_idx += 1
                self._cur_chunk_off = 0
        finished = self._decode_finished and (self._play_offset >= self._play_total_bytes)
        return written, finished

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
                        if len(data) % 2:
                            data = data[:-1]
                        self._append_pcm_chunk(data)
                finally:
                    with self._play_lock:
                        self._decode_finished = True
                    self._decode_ready_event.set()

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
                    os.path.abspath(file_path),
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
                bufsize=65536,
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
                bufsize=65536,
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
            remainder = b""
            try:
                while not stop_ev.is_set():
                    chunk = proc.stdout.read(16384)
                    if not chunk:
                        break
                    if remainder:
                        chunk = remainder + chunk
                        remainder = b""
                    if len(chunk) % 2:
                        remainder = chunk[-1:]
                        chunk = chunk[:-1]
                    if chunk:
                        self._append_pcm_chunk(chunk)
            except Exception:
                pass
            finally:
                with self._play_lock:
                    self._decode_finished = True
                self._decode_ready_event.set()
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        threading.Thread(target=_reader, name="nvgram-media-read", daemon=True).start()

    def _pause_playback(self) -> None:
        with self._play_lock:
            if self._play_state != "playing":
                return
            self._play_state = "paused"
            msg_id = self._play_msg_id
        if self._native_player is not None:
            self._native_player.pause()
        if msg_id is not None:
            self._emit_playback_state(msg_id, "paused")

    def _close_play_stream(self) -> None:
        stream = self._play_stream
        self._play_stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def _resume_playback(self) -> None:
        msg_id = self._play_msg_id
        if msg_id is None:
            return

        if self._native_player is not None and self._play_file_path:
            with self._play_lock:
                self._play_state = "playing"
            self._native_player.play()
            self._emit_playback_state(msg_id, "playing")
            return

        if self._play_total_bytes <= 0:
            return

        # Fast path: keep the existing PortAudio stream open across pause/resume (<1ms).
        if self._play_stream is not None:
            try:
                if self._play_stream.active:
                    with self._play_lock:
                        self._play_state = "playing"
                    self._emit_playback_state(msg_id, "playing")
                    return
            except Exception:
                pass
            self._close_play_stream()

        def callback(outdata: bytearray, frames: int, _t: Any, _status: Any) -> None:
            needed = frames * 2  # mono int16 = 2 bytes/frame
            mv = memoryview(outdata)
            with self._play_lock:
                if self._play_state != "playing":
                    mv[:needed] = b"\x00" * needed
                    return
                written, finished = self._read_pcm_into(mv, needed)
            if written < needed:
                mv[written:needed] = b"\x00" * (needed - written)
            if finished:
                with self._play_lock:
                    self._play_state = "stopped"
                self._emit_playback_state(msg_id, "stopped", natural_end=True)
                raise sd.CallbackStop()

        with self._play_lock:
            self._play_state = "playing"
        self._play_stream = sd.RawOutputStream(
            samplerate=int(48000 * self.playback_speed),
            channels=1,
            dtype="int16",
            blocksize=1024,
            latency=0.08,
            callback=callback,
        )
        self._play_stream.start()
        self._emit_playback_state(msg_id, "playing")

    def get_position_and_duration(self) -> tuple[float, float]:
        """Return (position_seconds, duration_seconds) for the active media item."""
        if self._native_player is not None and self._play_msg_id is not None and self._play_state != "stopped":
            pos = self._native_player.get_position()
            dur = self._native_player.get_duration() or self._play_duration_hint
            return pos, dur
        with self._play_lock:
            pos = self._play_offset / (48000 * 2)
            dur = (self._play_total_bytes / (48000 * 2)) or self._play_duration_hint
            return pos, dur

    def set_volume(self, volume: float) -> float:
        """Set playback volume in [0.0, 1.0]."""
        self.volume = max(0.0, min(1.0, float(volume)))
        if self._native_player is not None:
            self._native_player.set_volume(self.volume)
        if self._mpris is not None:
            self._mpris.notify_changed()
        return self.volume

    def seek_to(self, position_sec: float) -> bool:
        """Seek to an absolute timestamp in seconds."""
        if self._play_msg_id is None:
            return False
        target = max(0.0, float(position_sec))
        if self._native_player is not None and self._play_file_path:
            ok = self._native_player.seek(target)
            if ok and self._mpris is not None:
                self._mpris.notify_changed()
            return ok
        with self._play_lock:
            if not self._play_chunks:
                return False
            new_off = max(0, min(self._play_total_bytes - 2, int(target * 48000) * 2))
            new_off -= new_off % 2
            self._play_offset = new_off
            idx = max(0, bisect_right(self._chunk_starts, new_off) - 1)
            self._cur_chunk_idx = idx
            self._cur_chunk_off = new_off - self._chunk_starts[idx]
        return True

    def seek_relative(self, seconds: float) -> bool:
        """Seek forward or backward in the currently loaded audio."""
        if self._play_msg_id is None:
            return False
        if self._native_player is not None and self._play_file_path:
            pos, dur = self.get_position_and_duration()
            target = max(0.0, pos + seconds)
            if dur > 0:
                target = min(dur, target)
            return self.seek_to(target)
        if self._play_total_bytes <= 0:
            return False
        delta = int(seconds * 48000) * 2
        with self._play_lock:
            if not self._play_chunks:
                return False
            new_off = max(0, min(self._play_total_bytes - 2, self._play_offset + delta))
            new_off -= new_off % 2
            self._play_offset = new_off
            idx = max(0, bisect_right(self._chunk_starts, new_off) - 1)
            self._cur_chunk_idx = idx
            self._cur_chunk_off = new_off - self._chunk_starts[idx]
        return True

    def set_playback_speed(self, speed: float) -> float:
        """Set playback speed (clamped to 0.5x..2.0x)."""
        self.playback_speed = max(0.5, min(2.0, float(speed)))
        if self._native_player is not None and self._play_state != "stopped":
            self._native_player.set_speed(self.playback_speed)
            if self._mpris is not None:
                self._mpris.notify_changed()
            return self.playback_speed
        was_playing = self._play_state == "playing"
        self._close_play_stream()
        if was_playing:
            self._resume_playback()
        return self.playback_speed

    def cycle_playback_speed(self) -> float:
        """Cycle playback speed through 1.0x -> 1.25x -> 1.5x -> 2.0x -> 1.0x."""
        speeds = (1.0, 1.25, 1.5, 2.0)
        try:
            idx = speeds.index(self.playback_speed)
            next_spd = speeds[(idx + 1) % len(speeds)]
        except ValueError:
            next_spd = 1.0
        return self.set_playback_speed(next_spd)

    def stop_playback(self) -> None:
        prev_id = self._play_msg_id
        self._stream_stop_event.set()
        self._decode_ready_event.set()
        proc = self._decode_proc
        self._decode_proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        if self._native_player is not None:
            try:
                self._native_player.stop()
            except Exception:
                pass
        with self._play_lock:
            self._play_state = "stopped"
            self._play_msg_id = None
            self._play_file_id = 0
            self._play_file_path = ""
            self._play_offset = 0
            self._cur_chunk_idx = 0
            self._cur_chunk_off = 0
            self._play_total_bytes = 0
            self._play_chunks = []
            self._chunk_starts = []
            self._decode_finished = True
        self._close_play_stream()
        if prev_id is not None:
            self._emit_playback_state(prev_id, "stopped", include_metadata=True)

    @staticmethod
    def _decode_to_pcm_sync(file_path: str, sample_rate: int = 48000) -> bytes:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            try:
                res = subprocess.run(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-i",
                        os.path.abspath(file_path),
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
                    timeout=FFMPEG_DECODE_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                logger.warning(
                    "ffmpeg did not finish decoding %s within %ss; giving up on it",
                    file_path,
                    FFMPEG_DECODE_TIMEOUT_S,
                )
                res = None
            if res is not None and res.returncode == 0 and res.stdout:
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

    def cancel_recording(self) -> bool:
        """Stop recording and discard captured audio without encoding or sending."""
        if self._recording_stream is None:
            return False
        stream = self._recording_stream
        self._recording_stream = None
        self._recorded_chunks.clear()
        self._close_stream_sync(stream)
        return True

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
            try:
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
                    timeout=FFMPEG_ENCODE_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                # Fall through to the WAV file rather than losing the recording.
                logger.warning(
                    "ffmpeg did not finish encoding the voice note within %ss; sending WAV",
                    FFMPEG_ENCODE_TIMEOUT_S,
                )
                res = None
            if res is not None and res.returncode == 0 and ogg_path.exists():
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
            # Pad with brief trailing silence so PipeWire/PulseAudio drains short chimes
            # before the stream closes.
            tail = b"\x00\x00" * int(sample_rate * 0.08)
            with sd.RawOutputStream(samplerate=sample_rate, channels=1, dtype="int16") as st:
                st.write(pcm + tail)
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
        # Ignore muted chats
        if self._client is not None:
            chat = self._client.chats.get(event.chat_id, {})
            if int(chat.get("notification_settings", {}).get("mute_for", 0)) > 0:
                return
        # Suppress reconnect catch-up backlogs and rate-limit per-chat and global bursts
        conn_state = (
            str(getattr(self._client, "connection_state", "") or "")
            if self._client is not None
            else None
        )
        if not self._notif_limiter.allow(event.chat_id, msg, connection_state=conn_state):
            return
        self._last_msg_sound_at = self._notif_limiter.last_allowed_at

        pcm = await self._load_sound_pcm("msg_incoming.mp3")
        if pcm:
            await asyncio.to_thread(self._play_pcm_sync, pcm, 48000)
        else:
            await self.play_tone(freq_hz=880.0, duration_s=0.07)

    async def _on_message_sent(self, _event: MessageSendSucceeded) -> None:
        self.play_earcon("send")

    async def _on_message_send_failed(self, _event: MessageSendFailed) -> None:
        self.play_earcon("send_fail")

    def play_earcon(self, kind: str) -> None:
        """Play a UI/action sound asset using the same PCM playback path as incoming sounds."""
        if not self.earcons_enabled:
            return
        if kind == "send":
            now = time.monotonic()
            if now - self._last_send_earcon_at < 0.15:
                return
            self._last_send_earcon_at = now
        sound_files = {
            "send": "msg_send.mp3",
            "send_fail": "msg_send_fail.mp3",
            "record_start": "record_start.mp3",
            "record_discard": "record_discard.mp3",
            "delete": "msg_delete.mp3",
        }
        filename = sound_files.get(kind)
        if filename is not None and (self._sounds_dir / filename).is_file():
            threading.Thread(
                target=self._play_sound_file_sync,
                args=(filename,),
                name=f"nvgram-earcon-{kind}",
                daemon=True,
            ).start()
            return
        patterns = {
            # Crisp double-tap chime ("tak-tak") so outgoing sends are clearly distinct.
            "send": ((587.33, 0.045), (0.0, 0.025), (880.0, 0.075)),
            "send_fail": ((349.23, 0.06), (0.0, 0.025), (261.63, 0.095)),
            "record_start": ((659.25, 0.045), (0.0, 0.015), (880.0, 0.055)),
            "record_discard": ((523.25, 0.045), (0.0, 0.015), (349.23, 0.065)),
            "delete": ((392.0, 0.045), (0.0, 0.015), (261.63, 0.065)),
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

    def _play_sound_file_sync(self, filename: str) -> None:
        pcm = self._pcm_cache.get(filename)
        if not pcm:
            path = self._sounds_dir / filename
            if not path.is_file():
                return
            pcm = self._decode_to_pcm_sync(str(path), 48000)
            if pcm:
                self._pcm_cache[filename] = pcm
        if pcm:
            self._play_pcm_sync(pcm, 48000)

    @staticmethod
    def _synthesize_notes_pcm(
        notes: tuple[tuple[float, float], ...],
        sample_rate: int = 48000,
        amplitude: float = 0.38,
    ) -> bytes:
        """Synthesize smooth int16 mono PCM without requiring NumPy."""
        import array

        pcm = array.array("h")
        for freq_hz, duration_s in notes:
            n_samples = max(1, int(sample_rate * duration_s))
            if freq_hz <= 0.0:
                pcm.extend([0] * n_samples)
                continue
            attack = min(n_samples, max(1, int(sample_rate * 0.006)))
            for i in range(n_samples):
                t = i / sample_rate
                env = (i / attack) if i < attack else math.exp(-3.2 * (i - attack) / max(1, n_samples - attack))
                # Blend fundamental with a soft 2nd harmonic for a warm chime
                sample = (
                    0.82 * math.sin(2.0 * math.pi * freq_hz * t)
                    + 0.18 * math.sin(4.0 * math.pi * freq_hz * t)
                )
                val = int(max(-1.0, min(1.0, amplitude * env * sample)) * 32767)
                pcm.append(val)
        return pcm.tobytes()

    @classmethod
    def _play_notes_sync(
        cls,
        notes: tuple[tuple[float, float], ...],
        sample_rate: int = 48000,
    ) -> None:
        pcm = cls._synthesize_notes_pcm(notes, sample_rate=sample_rate)
        cls._play_pcm_sync(pcm, sample_rate=sample_rate)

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

    @classmethod
    def _play_tone_sync(cls, freq_hz: float, duration_s: float, sample_rate: int = 48000) -> None:
        pcm = cls._synthesize_notes_pcm(((freq_hz, duration_s),), sample_rate=sample_rate)
        cls._play_pcm_sync(pcm, sample_rate=sample_rate)

    @staticmethod
    def list_audio_devices() -> list[dict[str, Any]]:
        """Return available input/output audio devices for Settings UI."""
        try:
            return [dict(dev) for dev in sd.query_devices()]
        except Exception:
            return []
