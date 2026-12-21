"""Echo-free mix-minus PCM16 audio mixer and chime generator for merged P2P calls.

Uses NumPy vectorized int32 mixing when installed; falls back cleanly to Python's
stdlib ``array('h')`` so the app stays lightweight and zero-compile when NumPy
is not bundled (e.g. Flatpak builds).
"""

from __future__ import annotations

import math
import threading
from array import array
from collections import deque

from nvgram.media.denoise import RATE, SAMPLES

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None

_FRAME_BYTES = SAMPLES * 2  # 480 signed int16 samples (10 ms @ 48 kHz mono)


def using_numpy() -> bool:
    """Return True when the vectorized NumPy mixing path is active."""
    return _np is not None


def mix_pcm16(chunks: list[bytes]) -> bytes:
    """Mix one or more equal-length signed PCM16 mono frames with clipping."""
    non_empty = [c for c in chunks if c]
    if not non_empty:
        return bytes(_FRAME_BYTES)
    if len(non_empty) == 1:
        return non_empty[0]

    target_len = max(len(c) for c in non_empty)
    if target_len & 1:
        target_len -= 1
    if target_len <= 0:
        return b""

    if _np is not None:
        acc = _np.zeros(target_len // 2, dtype=_np.int32)
        for chunk in non_empty:
            arr = _np.frombuffer(chunk, dtype=_np.int16)
            acc[: len(arr)] += arr
        return _np.clip(acc, -32768, 32767).astype(_np.int16).tobytes()

    n = target_len // 2
    acc_py = [0] * n
    for chunk in non_empty:
        samples = array("h")
        samples.frombytes(chunk[:target_len])
        for i, s in enumerate(samples):
            acc_py[i] += s
    return array("h", (max(-32768, min(32767, v)) for v in acc_py)).tobytes()


def mono_to_stereo(mono_pcm: bytes) -> bytes:
    """Duplicate signed PCM16 mono samples identically to Left and Right channels."""
    if not mono_pcm:
        return b""
    usable = len(mono_pcm) & ~1
    if usable <= 0:
        return b""
    if _np is not None:
        arr = _np.frombuffer(mono_pcm[:usable], dtype=_np.int16)
        return _np.repeat(arr, 2).tobytes()
    mono = array("h")
    mono.frombytes(mono_pcm[:usable])
    out = array("h", [0]) * (len(mono) * 2)
    out[0::2] = mono
    out[1::2] = mono
    return out.tobytes()


def mix_mono_into_stereo(mono_pcm: bytes, stereo_pcm: bytes) -> bytes:
    """Overlay signed PCM16 mono onto L and R of a stereo PCM16 frame with no attenuation.

    When ``mono_pcm`` is silence, the returned frame is bit-for-bit identical to
    ``stereo_pcm``. When ``stereo_pcm`` is empty, returns dual-mono ``mono_pcm``.
    """
    if not stereo_pcm:
        return mono_to_stereo(mono_pcm)
    stereo_len = len(stereo_pcm) & ~3  # multiple of 4 bytes (2ch * int16)
    if stereo_len <= 0:
        return mono_to_stereo(mono_pcm)
    if not mono_pcm:
        return stereo_pcm[:stereo_len]
    mono_len = len(mono_pcm) & ~1
    if mono_len <= 0:
        return stereo_pcm[:stereo_len]

    frames = stereo_len // 4
    mono_frames = min(frames, mono_len // 2)

    if _np is not None:
        st = _np.frombuffer(stereo_pcm[:stereo_len], dtype=_np.int16).astype(_np.int32).reshape(frames, 2)
        mn = _np.frombuffer(mono_pcm[: mono_frames * 2], dtype=_np.int16).astype(_np.int32)
        st[:mono_frames, 0] += mn
        st[:mono_frames, 1] += mn
        return _np.clip(st, -32768, 32767).astype(_np.int16).tobytes()

    st_arr = array("h")
    st_arr.frombytes(stereo_pcm[:stereo_len])
    mn_arr = array("h")
    mn_arr.frombytes(mono_pcm[: mono_frames * 2])
    out = array("h", st_arr)
    for i in range(mono_frames):
        m = mn_arr[i]
        li = i * 2
        ri = li + 1
        lv = st_arr[li] + m
        rv = st_arr[ri] + m
        out[li] = -32768 if lv < -32768 else (32767 if lv > 32767 else lv)
        out[ri] = -32768 if rv < -32768 else (32767 if rv > 32767 else rv)
    return out.tobytes()


def make_chime(
    freqs: tuple[float, ...] = (523.25, 659.25),
    *,
    tone_ms: int = 85,
    amplitude: float = 0.22,
    sample_rate: int = RATE,
) -> bytes:
    """Synthesize a gentle multi-tone notification chime as signed PCM16 mono."""
    per_tone = max(1, sample_rate * tone_ms // 1000)
    fade = max(1, per_tone // 5)
    out = array("h")
    for freq in freqs:
        for i in range(per_tone):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i >= per_tone - fade:
                env = (per_tone - 1 - i) / fade
            sample = math.sin(2.0 * math.pi * freq * i / sample_rate)
            out.append(max(-32768, min(32767, int(sample * amplitude * env * 32767))))
    return out.tobytes()


def _split_frames(pcm: bytes, frame_bytes: int = _FRAME_BYTES) -> list[bytes]:
    frames: list[bytes] = []
    for offset in range(0, len(pcm), frame_bytes):
        chunk = pcm[offset : offset + frame_bytes]
        if len(chunk) < frame_bytes:
            chunk = chunk + bytes(frame_bytes - len(chunk))
        frames.append(chunk)
    return frames


JOIN_CHIME_FRAMES: tuple[bytes, ...] = tuple(_split_frames(make_chime((523.25, 659.25), tone_ms=80)))
LEAVE_CHIME_FRAMES: tuple[bytes, ...] = tuple(_split_frames(make_chime((440.0, 349.23), tone_ms=70)))


class ConferenceMixer:
    """Thread-safe mix-minus router for 2+ concurrent 1-on-1 P2P calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._legs: set[int] = set()
        self._latest_rx: dict[int, deque[bytes]] = {}
        self._chime_queues: dict[int, deque[bytes]] = {}
        self._speaker_chime: deque[bytes] = deque()

    def set_legs(self, user_ids: set[int] | list[int] | tuple[int, ...]) -> None:
        with self._lock:
            target = set(user_ids)
            for removed in list(self._legs - target):
                self._latest_rx.pop(removed, None)
                self._chime_queues.pop(removed, None)
            self._legs = target
            for uid in target:
                self._latest_rx.setdefault(uid, deque(maxlen=6))
                self._chime_queues.setdefault(uid, deque())

    def remove_leg(self, user_id: int) -> None:
        with self._lock:
            self._legs.discard(user_id)
            self._latest_rx.pop(user_id, None)
            self._chime_queues.pop(user_id, None)

    def clear(self) -> None:
        with self._lock:
            self._legs.clear()
            self._latest_rx.clear()
            self._chime_queues.clear()
            self._speaker_chime.clear()

    def push_remote(self, user_id: int, pcm: bytes) -> None:
        """Buffer one incoming 10 ms PCM16 frame from a remote peer."""
        if not pcm:
            return
        with self._lock:
            if user_id not in self._legs:
                return
            buf = self._latest_rx.setdefault(user_id, deque(maxlen=6))
            buf.append(pcm)

    def queue_chime(self, frames: tuple[bytes, ...], *, include_speaker: bool = True) -> None:
        """Queue a notification chime to play into every merged leg and local speaker."""
        with self._lock:
            for uid in self._legs:
                self._chime_queues.setdefault(uid, deque()).extend(frames)
            if include_speaker:
                self._speaker_chime.extend(frames)

    def mix_outgoing(self, target_user_id: int, mic_pcm: bytes) -> bytes:
        """Return mic + all other peers' audio + chime (no echo back to target)."""
        chunks: list[bytes] = []
        if mic_pcm:
            chunks.append(mic_pcm)
        with self._lock:
            for uid, buf in self._latest_rx.items():
                if uid == target_user_id or not buf:
                    continue
                chunks.append(buf[0])
            cq = self._chime_queues.get(target_user_id)
            if cq:
                chunks.append(cq.popleft())
        return mix_pcm16(chunks)

    def mix_speaker(self) -> bytes:
        """Pop one frame from each peer and return the combined local speaker frame."""
        chunks: list[bytes] = []
        with self._lock:
            for uid in list(self._legs):
                buf = self._latest_rx.get(uid)
                if buf:
                    chunks.append(buf.popleft())
            if self._speaker_chime:
                chunks.append(self._speaker_chime.popleft())
        if not chunks:
            return b""
        return mix_pcm16(chunks)
