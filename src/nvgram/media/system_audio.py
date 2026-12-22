"""Echo-free true-stereo desktop audio capture for Linux (PulseAudio / PipeWire).

Uses ``libpulse.so.0`` directly via ``ctypes`` (zero extra Python dependencies,
works natively and inside Flatpak's ``--socket=pulseaudio`` sandbox).

Instead of recording the master output sink (which loops NVGram's own call audio
back to the remote peer), this module enumerates and subscribes to every active
``sink-input`` playback stream, skips **only** NVGram's own streams, and attaches
a lightweight 48 kHz 2-channel stereo monitor ``pa_stream`` to every other app
(including apps that do not expose ``application.process.id``, such as
``qemu-system-x86_64``, and including ``speech-dispatcher`` / screen readers).

No virtual null-sink is created and the user's default output sink is never
modified. If NVGram closes or crashes, the audio server automatically cleans up
every monitor stream.
"""

from __future__ import annotations

import ctypes as ct
import logging
import os
import sys
import threading
from collections import deque
from functools import lru_cache
from typing import Any

from nvgram.media.call_mixer import mix_pcm16
from nvgram.media.denoise import RATE, SAMPLES
from nvgram.core.user_message import plain

logger = logging.getLogger(__name__)

# True desktop stereo format — never downmixed, no DSP, no gain scaling.
SYS_AUDIO_RATE = RATE
SYS_AUDIO_CHANNELS = 2
SYS_FRAME_BYTES = SAMPLES * SYS_AUDIO_CHANNELS * 2  # 480 frames * 2 ch * 2 bytes = 1920 B (10 ms)
_MAX_STREAM_FRAMES = 6  # 60 ms bounded per-app jitter buffer

# PulseAudio ABI constants.
_PA_INVALID_INDEX = 0xFFFFFFFF
_PA_SAMPLE_S16LE = 3
_PA_CHANNELS_MAX = 32

_PA_CONTEXT_UNCONNECTED = 0
_PA_CONTEXT_READY = 4
_PA_CONTEXT_FAILED = 5
_PA_CONTEXT_TERMINATED = 6

_PA_STREAM_CREATING = 1
_PA_STREAM_READY = 2
_PA_STREAM_ADJUST_LATENCY = 0x2000

_PA_SUBSCRIPTION_MASK_SINK = 0x0001
_PA_SUBSCRIPTION_MASK_SINK_INPUT = 0x0004
_PA_SUBSCRIPTION_EVENT_FACILITY_MASK = 0x000F
_PA_SUBSCRIPTION_EVENT_TYPE_MASK = 0x0030
_PA_SUBSCRIPTION_EVENT_SINK = 0x0000
_PA_SUBSCRIPTION_EVENT_SINK_INPUT = 0x0002
_PA_SUBSCRIPTION_EVENT_NEW = 0x0000
_PA_SUBSCRIPTION_EVENT_CHANGE = 0x0010
_PA_SUBSCRIPTION_EVENT_REMOVE = 0x0020


class _PASampleSpec(ct.Structure):
    _fields_ = [
        ("format", ct.c_int),
        ("rate", ct.c_uint32),
        ("channels", ct.c_uint8),
    ]


class _PAChannelMap(ct.Structure):
    _fields_ = [
        ("channels", ct.c_uint8),
        ("map", ct.c_int * _PA_CHANNELS_MAX),
    ]


class _PACVolume(ct.Structure):
    _fields_ = [
        ("channels", ct.c_uint8),
        ("values", ct.c_uint32 * _PA_CHANNELS_MAX),
    ]


class _PABufferAttr(ct.Structure):
    _fields_ = [
        ("maxlength", ct.c_uint32),
        ("tlength", ct.c_uint32),
        ("prebuf", ct.c_uint32),
        ("minreq", ct.c_uint32),
        ("fragsize", ct.c_uint32),
    ]


class _PASinkInfo(ct.Structure):
    _fields_ = [
        ("name", ct.c_char_p),
        ("index", ct.c_uint32),
        ("description", ct.c_char_p),
        ("sample_spec", _PASampleSpec),
        ("channel_map", _PAChannelMap),
        ("owner_module", ct.c_uint32),
        ("volume", _PACVolume),
        ("mute", ct.c_int),
        ("monitor_source", ct.c_uint32),
        ("monitor_source_name", ct.c_char_p),
    ]


class _PASinkInputInfo(ct.Structure):
    _fields_ = [
        ("index", ct.c_uint32),
        ("name", ct.c_char_p),
        ("owner_module", ct.c_uint32),
        ("client", ct.c_uint32),
        ("sink", ct.c_uint32),
        ("sample_spec", _PASampleSpec),
        ("channel_map", _PAChannelMap),
        ("volume", _PACVolume),
        ("buffer_usec", ct.c_uint64),
        ("sink_usec", ct.c_uint64),
        ("resample_method", ct.c_char_p),
        ("driver", ct.c_char_p),
        ("mute", ct.c_int),
        ("proplist", ct.c_void_p),
    ]


_PA_NOTIFY_CB = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_void_p)
_PA_SUCCESS_CB = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_void_p)
_PA_SUBSCRIBE_CB = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_uint32, ct.c_void_p)
_PA_SINK_INFO_CB = ct.CFUNCTYPE(
    None, ct.c_void_p, ct.POINTER(_PASinkInfo), ct.c_int, ct.c_void_p
)
_PA_SINK_INPUT_INFO_CB = ct.CFUNCTYPE(
    None, ct.c_void_p, ct.POINTER(_PASinkInputInfo), ct.c_int, ct.c_void_p
)
_PA_STREAM_REQ_CB = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_size_t, ct.c_void_p)


@lru_cache(maxsize=1)
def _load_libpulse() -> Any:
    """Load ``libpulse.so.0`` on Linux, or return None if unavailable."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        lib = ct.CDLL("libpulse.so.0")

        lib.pa_threaded_mainloop_new.argtypes = []
        lib.pa_threaded_mainloop_new.restype = ct.c_void_p
        lib.pa_threaded_mainloop_get_api.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_get_api.restype = ct.c_void_p
        lib.pa_threaded_mainloop_start.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_start.restype = ct.c_int
        lib.pa_threaded_mainloop_stop.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_stop.restype = None
        lib.pa_threaded_mainloop_free.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_free.restype = None
        lib.pa_threaded_mainloop_lock.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_lock.restype = None
        lib.pa_threaded_mainloop_unlock.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_unlock.restype = None
        lib.pa_threaded_mainloop_wait.argtypes = [ct.c_void_p]
        lib.pa_threaded_mainloop_wait.restype = None
        lib.pa_threaded_mainloop_signal.argtypes = [ct.c_void_p, ct.c_int]
        lib.pa_threaded_mainloop_signal.restype = None

        lib.pa_context_new.argtypes = [ct.c_void_p, ct.c_char_p]
        lib.pa_context_new.restype = ct.c_void_p
        lib.pa_context_set_state_callback.argtypes = [ct.c_void_p, _PA_NOTIFY_CB, ct.c_void_p]
        lib.pa_context_set_state_callback.restype = None
        lib.pa_context_connect.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_int, ct.c_void_p]
        lib.pa_context_connect.restype = ct.c_int
        lib.pa_context_disconnect.argtypes = [ct.c_void_p]
        lib.pa_context_disconnect.restype = None
        lib.pa_context_unref.argtypes = [ct.c_void_p]
        lib.pa_context_unref.restype = None
        lib.pa_context_get_state.argtypes = [ct.c_void_p]
        lib.pa_context_get_state.restype = ct.c_int

        lib.pa_context_get_sink_info_list.argtypes = [ct.c_void_p, _PA_SINK_INFO_CB, ct.c_void_p]
        lib.pa_context_get_sink_info_list.restype = ct.c_void_p
        lib.pa_context_get_sink_info_by_index.argtypes = [
            ct.c_void_p,
            ct.c_uint32,
            _PA_SINK_INFO_CB,
            ct.c_void_p,
        ]
        lib.pa_context_get_sink_info_by_index.restype = ct.c_void_p
        lib.pa_context_get_sink_input_info_list.argtypes = [
            ct.c_void_p,
            _PA_SINK_INPUT_INFO_CB,
            ct.c_void_p,
        ]
        lib.pa_context_get_sink_input_info_list.restype = ct.c_void_p
        lib.pa_context_get_sink_input_info.argtypes = [
            ct.c_void_p,
            ct.c_uint32,
            _PA_SINK_INPUT_INFO_CB,
            ct.c_void_p,
        ]
        lib.pa_context_get_sink_input_info.restype = ct.c_void_p

        lib.pa_context_set_subscribe_callback.argtypes = [
            ct.c_void_p,
            _PA_SUBSCRIBE_CB,
            ct.c_void_p,
        ]
        lib.pa_context_set_subscribe_callback.restype = None
        lib.pa_context_subscribe.argtypes = [
            ct.c_void_p,
            ct.c_int,
            _PA_SUCCESS_CB,
            ct.c_void_p,
        ]
        lib.pa_context_subscribe.restype = ct.c_void_p

        lib.pa_operation_unref.argtypes = [ct.c_void_p]
        lib.pa_operation_unref.restype = None

        lib.pa_proplist_gets.argtypes = [ct.c_void_p, ct.c_char_p]
        lib.pa_proplist_gets.restype = ct.c_char_p

        lib.pa_stream_new.argtypes = [
            ct.c_void_p,
            ct.c_char_p,
            ct.POINTER(_PASampleSpec),
            ct.c_void_p,
        ]
        lib.pa_stream_new.restype = ct.c_void_p
        lib.pa_stream_set_monitor_stream.argtypes = [ct.c_void_p, ct.c_uint32]
        lib.pa_stream_set_monitor_stream.restype = ct.c_int
        lib.pa_stream_get_state.argtypes = [ct.c_void_p]
        lib.pa_stream_get_state.restype = ct.c_int
        lib.pa_stream_set_read_callback.argtypes = [ct.c_void_p, _PA_STREAM_REQ_CB, ct.c_void_p]
        lib.pa_stream_set_read_callback.restype = None
        lib.pa_stream_connect_record.argtypes = [
            ct.c_void_p,
            ct.c_char_p,
            ct.POINTER(_PABufferAttr),
            ct.c_int,
        ]
        lib.pa_stream_connect_record.restype = ct.c_int
        lib.pa_stream_peek.argtypes = [
            ct.c_void_p,
            ct.POINTER(ct.c_void_p),
            ct.POINTER(ct.c_size_t),
        ]
        lib.pa_stream_peek.restype = ct.c_int
        lib.pa_stream_drop.argtypes = [ct.c_void_p]
        lib.pa_stream_drop.restype = ct.c_int
        lib.pa_stream_disconnect.argtypes = [ct.c_void_p]
        lib.pa_stream_disconnect.restype = ct.c_int
        lib.pa_stream_unref.argtypes = [ct.c_void_p]
        lib.pa_stream_unref.restype = None

        return lib
    except (OSError, AttributeError):
        logger.warning("libpulse.so.0 unavailable; system audio sharing disabled", exc_info=True)
        return None


def is_supported() -> bool:
    """Return True when native Linux PulseAudio/PipeWire capture is available."""
    return _load_libpulse() is not None


def should_exclude_sink_input(props: dict[str, str], *, own_pid: int | None = None) -> bool:
    """Return True **only** for NVGram's own audio playback streams.

    Every other application — including ``speech-dispatcher``, ``espeak-ng``,
    ``orca``, and apps that omit ``application.process.id`` (such as
    ``qemu-system-x86_64``) — returns ``False`` and is captured as-is.
    """
    pid = os.getpid() if own_pid is None else own_pid
    stream_pid = str(props.get("application.process.id", "") or "").strip()
    if stream_pid and stream_pid == str(pid):
        return True
    for key in ("application.name", "node.name", "application.process.binary", "media.name"):
        val = str(props.get(key, "") or "").lower()
        if "nvgram" in val:
            return True
    return False


def _read_props(lib: Any, proplist: Any) -> dict[str, str]:
    if not proplist:
        return {}
    out: dict[str, str] = {}
    for key in (
        "application.process.id",
        "application.name",
        "node.name",
        "application.process.binary",
        "media.name",
    ):
        raw = lib.pa_proplist_gets(proplist, key.encode("utf-8"))
        if raw:
            try:
                out[key] = raw.decode("utf-8", errors="replace")
            except Exception:
                pass
    return out


class _AppStream:
    """State for one attached per-app stereo monitor ``pa_stream``."""

    __slots__ = ("index", "sink", "label", "handle", "read_cb", "partial", "frames")

    def __init__(self, index: int, sink: int, label: str) -> None:
        self.index = index
        self.sink = sink
        self.label = label
        self.handle: Any = None
        self.read_cb: Any = None
        self.partial = bytearray()
        self.frames: deque[bytes] = deque(maxlen=_MAX_STREAM_FRAMES)


class SystemAudioCapture:
    """Captures all desktop audio except NVGram as 48 kHz 2-channel stereo PCM16."""

    def __init__(self, *, own_pid: int | None = None) -> None:
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._lock = threading.Lock()
        self._lib: Any = None
        self._mainloop: Any = None
        self._context: Any = None
        self._running = False
        self._sinks: dict[int, str] = {}
        self._streams: dict[int, _AppStream] = {}
        # Hold ctypes callback references alive for the duration of the connection.
        self._callbacks: list[Any] = []
        # Per-consumer fan-out so merged multi-leg calls read the same stereo frame.
        self._consumer_queues: dict[int, deque[bytes]] = {}
        self.peak: int = 0
        self.drops: int = 0
        self.last_error: str = ""

    @staticmethod
    def is_supported() -> bool:
        return is_supported()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def active_apps(self) -> list[str]:
        with self._lock:
            return sorted({s.label for s in self._streams.values() if s.label})

    def add_consumer(self, consumer_id: int) -> None:
        with self._lock:
            self._consumer_queues.setdefault(consumer_id, deque(maxlen=_MAX_STREAM_FRAMES))

    def remove_consumer(self, consumer_id: int) -> None:
        with self._lock:
            self._consumer_queues.pop(consumer_id, None)

    def _push_app_pcm(self, stream: _AppStream, data: bytes) -> None:
        """Slice arbitrary PulseAudio chunks into exact 10 ms stereo frames."""
        if not data:
            return
        with self._lock:
            stream.partial.extend(data)
            while len(stream.partial) >= SYS_FRAME_BYTES:
                frame = bytes(stream.partial[:SYS_FRAME_BYTES])
                del stream.partial[:SYS_FRAME_BYTES]
                if len(stream.frames) >= _MAX_STREAM_FRAMES:
                    self.drops += 1
                stream.frames.append(frame)

    def _mix_one_tick_locked(self) -> bytes:
        """Pop one stereo 10 ms frame from each active app and sum them."""
        chunks: list[bytes] = []
        for st in self._streams.values():
            if st.frames:
                chunks.append(st.frames.popleft())
        if not chunks:
            return b""
        mixed = mix_pcm16(chunks)
        if mixed:
            self.peak = max(map(abs, memoryview(mixed).cast("h")), default=0) * 100 // 32768
        return mixed

    def read_frame(self, consumer_id: int) -> bytes:
        """Return the next 1920-byte stereo 10 ms frame for ``consumer_id``, or ``b''``."""
        with self._lock:
            q = self._consumer_queues.get(consumer_id)
            if q is None:
                q = deque(maxlen=_MAX_STREAM_FRAMES)
                self._consumer_queues[consumer_id] = q
            if q:
                return q.popleft()
            mixed = self._mix_one_tick_locked()
            if not mixed:
                return b""
            for cid, cq in self._consumer_queues.items():
                if cid != consumer_id:
                    cq.append(mixed)
            return mixed

    # --- Lifecycle ---

    def start(self) -> bool:
        """Connect to PulseAudio/PipeWire and start capturing non-NVGram stereo audio."""
        if self._running:
            return True
        lib = _load_libpulse()
        if lib is None:
            self.last_error = "libpulse.so.0 unavailable"
            return False

        self.last_error = ""
        self._lib = lib
        ml = lib.pa_threaded_mainloop_new()
        if not ml:
            self.last_error = "Could not create PulseAudio mainloop"
            return False
        self._mainloop = ml
        api = lib.pa_threaded_mainloop_get_api(ml)
        ctx = lib.pa_context_new(api, b"NVGram System Audio")
        if not ctx:
            lib.pa_threaded_mainloop_free(ml)
            self._mainloop = None
            self.last_error = "Could not create PulseAudio context"
            return False
        self._context = ctx

        state_holder = {"state": _PA_CONTEXT_UNCONNECTED}

        def _on_state(c: Any, _ud: Any) -> None:
            st = int(lib.pa_context_get_state(c))
            state_holder["state"] = st
            lib.pa_threaded_mainloop_signal(ml, 0)

        state_cb = _PA_NOTIFY_CB(_on_state)
        sub_cb = _PA_SUBSCRIBE_CB(self._on_subscribe_event)
        sink_cb = _PA_SINK_INFO_CB(self._on_sink_info)
        input_cb = _PA_SINK_INPUT_INFO_CB(self._on_sink_input_info)
        noop_cb = _PA_SUCCESS_CB(lambda _c, _ok, _ud: None)
        self._callbacks = [state_cb, sub_cb, sink_cb, input_cb, noop_cb]

        lib.pa_context_set_state_callback(ctx, state_cb, None)
        lib.pa_context_set_subscribe_callback(ctx, sub_cb, None)

        lib.pa_threaded_mainloop_lock(ml)
        try:
            if lib.pa_context_connect(ctx, None, 0, None) < 0:
                self.last_error = "Could not connect to PulseAudio/PipeWire"
                return False
            if lib.pa_threaded_mainloop_start(ml) < 0:
                self.last_error = "Could not start PulseAudio mainloop"
                return False
            while state_holder["state"] not in (
                _PA_CONTEXT_READY,
                _PA_CONTEXT_FAILED,
                _PA_CONTEXT_TERMINATED,
            ):
                lib.pa_threaded_mainloop_wait(ml)
            if state_holder["state"] != _PA_CONTEXT_READY:
                self.last_error = "PulseAudio/PipeWire connection failed"
                return False

            # Enumerate sinks first (so sink -> monitor source names are cached),
            # then enumerate existing sink-inputs, then subscribe for hot-plugging.
            op = lib.pa_context_get_sink_info_list(ctx, sink_cb, None)
            if op:
                lib.pa_operation_unref(op)
            op = lib.pa_context_get_sink_input_info_list(ctx, input_cb, None)
            if op:
                lib.pa_operation_unref(op)
            op = lib.pa_context_subscribe(
                ctx,
                _PA_SUBSCRIPTION_MASK_SINK | _PA_SUBSCRIPTION_MASK_SINK_INPUT,
                noop_cb,
                None,
            )
            if op:
                lib.pa_operation_unref(op)
            self._running = True
            logger.info("System audio sharing started (stereo %d Hz, excluding PID %d)", SYS_AUDIO_RATE, self._own_pid)
            return True
        except Exception as exc:
            self.last_error = plain(exc)
            logger.warning("Failed to start system audio sharing", exc_info=True)
            return False
        finally:
            lib.pa_threaded_mainloop_unlock(ml)
            if not self._running:
                self.stop()

    def stop(self) -> None:
        """Disconnect all monitor streams and tear down the PulseAudio context."""
        lib = self._lib
        ml = self._mainloop
        ctx = self._context
        self._running = False
        if lib is not None and ml is not None:
            try:
                lib.pa_threaded_mainloop_lock(ml)
                with self._lock:
                    handles = [s.handle for s in self._streams.values() if s.handle]
                    self._streams.clear()
                    self._sinks.clear()
                    self._consumer_queues.clear()
                for h in handles:
                    try:
                        lib.pa_stream_disconnect(h)
                        lib.pa_stream_unref(h)
                    except Exception:
                        pass
                if ctx:
                    lib.pa_context_disconnect(ctx)
                    lib.pa_context_unref(ctx)
                lib.pa_threaded_mainloop_unlock(ml)
                lib.pa_threaded_mainloop_stop(ml)
            except Exception:
                logger.debug("Error tearing down PulseAudio mainloop", exc_info=True)
            try:
                lib.pa_threaded_mainloop_free(ml)
            except Exception:
                pass
        else:
            with self._lock:
                self._streams.clear()
                self._sinks.clear()
                self._consumer_queues.clear()
        self._context = None
        self._mainloop = None
        self._callbacks.clear()
        self.peak = 0

    # --- PulseAudio callbacks (run inside pa_threaded_mainloop thread) ---

    def _on_subscribe_event(self, ctx: Any, event_type: int, idx: int, _ud: Any) -> None:
        lib = self._lib
        if lib is None or not ctx:
            return
        facility = event_type & _PA_SUBSCRIPTION_EVENT_FACILITY_MASK
        kind = event_type & _PA_SUBSCRIPTION_EVENT_TYPE_MASK

        if facility == _PA_SUBSCRIPTION_EVENT_SINK:
            if kind == _PA_SUBSCRIPTION_EVENT_REMOVE:
                with self._lock:
                    self._sinks.pop(idx, None)
            else:
                op = lib.pa_context_get_sink_info_by_index(ctx, idx, self._callbacks[2], None)
                if op:
                    lib.pa_operation_unref(op)
            return

        if facility == _PA_SUBSCRIPTION_EVENT_SINK_INPUT:
            if kind == _PA_SUBSCRIPTION_EVENT_REMOVE:
                self._detach_stream(idx)
            elif kind in (_PA_SUBSCRIPTION_EVENT_NEW, _PA_SUBSCRIPTION_EVENT_CHANGE):
                op = lib.pa_context_get_sink_input_info(ctx, idx, self._callbacks[3], None)
                if op:
                    lib.pa_operation_unref(op)

    def _on_sink_info(self, _ctx: Any, info_ptr: Any, eol: int, _ud: Any) -> None:
        if eol or not info_ptr:
            return
        info = info_ptr.contents
        if info.monitor_source_name:
            mon = info.monitor_source_name.decode("utf-8", errors="replace")
            with self._lock:
                self._sinks[int(info.index)] = mon

    def _on_sink_input_info(self, _ctx: Any, info_ptr: Any, eol: int, _ud: Any) -> None:
        if eol or not info_ptr:
            return
        lib = self._lib
        if lib is None:
            return
        info = info_ptr.contents
        idx = int(info.index)
        sink_idx = int(info.sink)
        if sink_idx == _PA_INVALID_INDEX:
            self._detach_stream(idx)
            return
        props = _read_props(lib, info.proplist)
        if should_exclude_sink_input(props, own_pid=self._own_pid):
            self._detach_stream(idx)
            return
        label = (
            props.get("application.name")
            or props.get("node.name")
            or (info.name.decode("utf-8", errors="replace") if info.name else "")
            or f"stream-{idx}"
        )
        with self._lock:
            existing = self._streams.get(idx)
            if existing is not None and existing.sink == sink_idx:
                existing.label = label
                if existing.handle and int(lib.pa_stream_get_state(existing.handle)) == _PA_STREAM_READY:
                    return
            monitor = self._sinks.get(sink_idx, "@DEFAULT_MONITOR@")
        if existing is not None:
            self._detach_stream(idx)
        self._attach_stream(idx, sink_idx, monitor, label)

    def _attach_stream(self, idx: int, sink_idx: int, monitor: str, label: str) -> None:
        lib = self._lib
        ctx = self._context
        if lib is None or not ctx:
            return
        spec = _PASampleSpec(format=_PA_SAMPLE_S16LE, rate=SYS_AUDIO_RATE, channels=SYS_AUDIO_CHANNELS)
        stream_name = f"NVGram capture {label}".encode("utf-8", errors="replace")
        handle = lib.pa_stream_new(ctx, stream_name, ct.byref(spec), None)
        if not handle:
            logger.debug("pa_stream_new failed for sink-input %d (%s)", idx, label)
            return
        if lib.pa_stream_set_monitor_stream(handle, idx) < 0:
            lib.pa_stream_unref(handle)
            return

        app = _AppStream(idx, sink_idx, label)
        app.handle = handle

        def _on_read(s: Any, _nbytes: int, _ud: Any) -> None:
            data_ptr = ct.c_void_p()
            size = ct.c_size_t(0)
            while True:
                if lib.pa_stream_peek(s, ct.byref(data_ptr), ct.byref(size)) < 0:
                    break
                n = int(size.value)
                if n == 0:
                    break
                if data_ptr.value:
                    chunk = ct.string_at(data_ptr.value, n)
                    self._push_app_pcm(app, chunk)
                elif n > 0:
                    # Hole in the PulseAudio ring buffer -> exact silence bytes.
                    self._push_app_pcm(app, bytes(n))
                lib.pa_stream_drop(s)

        app.read_cb = _PA_STREAM_REQ_CB(_on_read)
        lib.pa_stream_set_read_callback(handle, app.read_cb, None)

        attr = _PABufferAttr(
            maxlength=_PA_INVALID_INDEX,
            tlength=_PA_INVALID_INDEX,
            prebuf=_PA_INVALID_INDEX,
            minreq=_PA_INVALID_INDEX,
            fragsize=SYS_FRAME_BYTES,
        )
        with self._lock:
            self._streams[idx] = app
        if lib.pa_stream_connect_record(handle, monitor.encode("utf-8"), ct.byref(attr), _PA_STREAM_ADJUST_LATENCY) < 0:
            with self._lock:
                self._streams.pop(idx, None)
            lib.pa_stream_unref(handle)
            logger.debug("pa_stream_connect_record failed for sink-input %d (%s)", idx, label)
            return
        logger.info("Capturing stereo app stream #%d: %s (sink=%d)", idx, label, sink_idx)

    def _detach_stream(self, idx: int) -> None:
        lib = self._lib
        with self._lock:
            app = self._streams.pop(idx, None)
        if app is None or lib is None or not app.handle:
            return
        try:
            lib.pa_stream_disconnect(app.handle)
            lib.pa_stream_unref(app.handle)
        except Exception:
            pass
        app.handle = None
