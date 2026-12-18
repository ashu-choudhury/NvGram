"""OS-native media playback backends (GStreamer playbin on Linux, MCI on Windows)."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

# GStreamer 1.0 constants
_GST_STATE_NULL = 1
_GST_STATE_READY = 2
_GST_STATE_PAUSED = 3
_GST_STATE_PLAYING = 4
_GST_FORMAT_TIME = 3
_GST_SEEK_FLAG_FLUSH = 1 << 0
_GST_SEEK_FLAG_KEY_UNIT = 1 << 2
_GST_SEEK_TYPE_NONE = 0
_GST_SEEK_TYPE_SET = 1
_GST_MESSAGE_EOS = 1 << 0
_GST_MESSAGE_ERROR = 1 << 1
_GST_PLAY_FLAG_AUDIO = 1 << 1
_GST_SECOND = 1_000_000_000


class NativePlayerBackend(Protocol):
    """Unified interface for OS-native audio playback backends."""

    on_eos: Callable[[], None] | None
    on_error: Callable[[str], None] | None

    def load(self, file_path: str, *, volume: float = 1.0, speed: float = 1.0) -> None: ...
    def play(self) -> None: ...
    def pause(self) -> None: ...
    def stop(self) -> None: ...
    def seek(self, position_sec: float) -> bool: ...
    def set_speed(self, speed: float) -> None: ...
    def set_volume(self, volume: float) -> None: ...
    def get_position(self) -> float: ...
    def get_duration(self) -> float: ...
    def close(self) -> None: ...


class GStreamerPlayer:
    """Native Linux stereo/multichannel media player backed by libgstreamer-1.0 playbin."""

    _gst: ctypes.CDLL | None = None
    _gobj: ctypes.CDLL | None = None
    _init_attempted: bool = False
    _init_ok: bool = False

    @classmethod
    def is_available(cls) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        if cls._init_attempted:
            return cls._init_ok
        cls._init_attempted = True
        try:
            gst = ctypes.CDLL("libgstreamer-1.0.so.0")
            gobj = ctypes.CDLL("libgobject-2.0.so.0")
            gst.gst_init.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            gst.gst_init.restype = None
            gst.gst_element_factory_make.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            gst.gst_element_factory_make.restype = ctypes.c_void_p
            gst.gst_element_set_state.argtypes = [ctypes.c_void_p, ctypes.c_int]
            gst.gst_element_set_state.restype = ctypes.c_int
            gst.gst_element_get_bus.argtypes = [ctypes.c_void_p]
            gst.gst_element_get_bus.restype = ctypes.c_void_p
            gst.gst_bus_pop_filtered.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            gst.gst_bus_pop_filtered.restype = ctypes.c_void_p
            gst.gst_mini_object_unref.argtypes = [ctypes.c_void_p]
            gst.gst_mini_object_unref.restype = None
            gst.gst_object_unref.argtypes = [ctypes.c_void_p]
            gst.gst_object_unref.restype = None
            gst.gst_element_query_position.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int64),
            ]
            gst.gst_element_query_position.restype = ctypes.c_int
            gst.gst_element_query_duration.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int64),
            ]
            gst.gst_element_query_duration.restype = ctypes.c_int
            gst.gst_element_seek.argtypes = [
                ctypes.c_void_p,
                ctypes.c_double,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int64,
                ctypes.c_int,
                ctypes.c_int64,
            ]
            gst.gst_element_seek.restype = ctypes.c_int
            gobj.g_object_unref.argtypes = [ctypes.c_void_p]
            gobj.g_object_unref.restype = None

            gst.gst_init(None, None)
            cls._gst = gst
            cls._gobj = gobj
            cls._init_ok = True
        except Exception as err:
            logger.debug("GStreamer unavailable: %s", err)
            cls._init_ok = False
        return cls._init_ok

    def __init__(self) -> None:
        if not self.is_available():
            raise RuntimeError("GStreamer is not available")
        assert self._gst is not None and self._gobj is not None
        self._gst_lib = self._gst
        self._gobj_lib = self._gobj
        self._lock = threading.Lock()
        self._playbin: int | None = None
        self._bus: int | None = None
        self._speed: float = 1.0
        self._volume: float = 1.0
        self._poll_stop = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self.on_eos: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None

    def _ensure_pipeline(self) -> int:
        if self._playbin is not None:
            return self._playbin
        pb = self._gst_lib.gst_element_factory_make(b"playbin", b"nvgram-playbin")
        if not pb:
            raise RuntimeError("GStreamer playbin element is unavailable")
        # Audio-only flag skips video decoding when playing video audio tracks
        self._gobj_lib.g_object_set(
            ctypes.c_void_p(pb),
            ctypes.c_char_p(b"flags"),
            ctypes.c_int(_GST_PLAY_FLAG_AUDIO),
            ctypes.c_void_p(None),
        )
        self._playbin = pb
        self._bus = self._gst_lib.gst_element_get_bus(ctypes.c_void_p(pb))
        return pb

    def _start_bus_poller(self) -> None:
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._poll_stop.clear()

        def _poll() -> None:
            while not self._poll_stop.is_set():
                bus = self._bus
                if not bus:
                    break
                eos_msg = self._gst_lib.gst_bus_pop_filtered(ctypes.c_void_p(bus), _GST_MESSAGE_EOS)
                if eos_msg:
                    self._gst_lib.gst_mini_object_unref(ctypes.c_void_p(eos_msg))
                    cb = self.on_eos
                    if cb:
                        cb()
                    break
                err_msg = self._gst_lib.gst_bus_pop_filtered(ctypes.c_void_p(bus), _GST_MESSAGE_ERROR)
                if err_msg:
                    self._gst_lib.gst_mini_object_unref(ctypes.c_void_p(err_msg))
                    cb = self.on_error
                    if cb:
                        cb("GStreamer playback error")
                    break
                time.sleep(0.05)
        self._poll_thread = threading.Thread(target=_poll, name="nvgram-gst-bus", daemon=True)
        self._poll_thread.start()

    def load(self, file_path: str, *, volume: float = 1.0, speed: float = 1.0) -> None:
        self.stop()
        pb = self._ensure_pipeline()
        uri = Path(file_path).resolve().as_uri().encode("utf-8")
        self._speed = max(0.25, min(4.0, float(speed)))
        self._volume = max(0.0, min(1.0, float(volume)))
        self._gobj_lib.g_object_set(
            ctypes.c_void_p(pb),
            ctypes.c_char_p(b"uri"),
            ctypes.c_char_p(uri),
            ctypes.c_char_p(b"volume"),
            ctypes.c_double(self._volume),
            ctypes.c_void_p(None),
        )
        self._gst_lib.gst_element_set_state(ctypes.c_void_p(pb), _GST_STATE_PAUSED)
        if abs(self._speed - 1.0) > 0.01:
            self.set_speed(self._speed)

    def play(self) -> None:
        pb = self._playbin
        if not pb:
            return
        self._gst_lib.gst_element_set_state(ctypes.c_void_p(pb), _GST_STATE_PLAYING)
        self._start_bus_poller()

    def pause(self) -> None:
        pb = self._playbin
        if not pb:
            return
        self._gst_lib.gst_element_set_state(ctypes.c_void_p(pb), _GST_STATE_PAUSED)

    def stop(self) -> None:
        self._poll_stop.set()
        pb = self._playbin
        if pb:
            self._gst_lib.gst_element_set_state(ctypes.c_void_p(pb), _GST_STATE_NULL)

    def seek(self, position_sec: float) -> bool:
        pb = self._playbin
        if not pb:
            return False
        pos_ns = max(0, int(position_sec * _GST_SECOND))
        ok = self._gst_lib.gst_element_seek(
            ctypes.c_void_p(pb),
            ctypes.c_double(self._speed),
            _GST_FORMAT_TIME,
            _GST_SEEK_FLAG_FLUSH | _GST_SEEK_FLAG_KEY_UNIT,
            _GST_SEEK_TYPE_SET,
            ctypes.c_int64(pos_ns),
            _GST_SEEK_TYPE_NONE,
            ctypes.c_int64(-1),
        )
        return bool(ok)

    def set_speed(self, speed: float) -> None:
        self._speed = max(0.25, min(4.0, float(speed)))
        if self._playbin:
            pos = self.get_position()
            self.seek(pos)

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        pb = self._playbin
        if pb:
            self._gobj_lib.g_object_set(
                ctypes.c_void_p(pb),
                ctypes.c_char_p(b"volume"),
                ctypes.c_double(self._volume),
                ctypes.c_void_p(None),
            )

    def get_position(self) -> float:
        pb = self._playbin
        if not pb:
            return 0.0
        cur = ctypes.c_int64(0)
        ok = self._gst_lib.gst_element_query_position(
            ctypes.c_void_p(pb), _GST_FORMAT_TIME, ctypes.byref(cur)
        )
        return max(0.0, cur.value / _GST_SECOND) if ok and cur.value >= 0 else 0.0

    def get_duration(self) -> float:
        pb = self._playbin
        if not pb:
            return 0.0
        dur = ctypes.c_int64(0)
        ok = self._gst_lib.gst_element_query_duration(
            ctypes.c_void_p(pb), _GST_FORMAT_TIME, ctypes.byref(dur)
        )
        return max(0.0, dur.value / _GST_SECOND) if ok and dur.value >= 0 else 0.0

    def close(self) -> None:
        self.stop()
        if self._bus:
            self._gst_lib.gst_object_unref(ctypes.c_void_p(self._bus))
            self._bus = None
        if self._playbin:
            self._gobj_lib.g_object_unref(ctypes.c_void_p(self._playbin))
            self._playbin = None


class WindowsMciPlayer:
    """Native Windows media player backed by winmm.dll mciSendStringW (zero extra deps)."""

    _alias = "nvgram_media"

    @classmethod
    def is_available(cls) -> bool:
        return sys.platform == "win32"

    def __init__(self) -> None:
        if not self.is_available():
            raise RuntimeError("Windows MCI is only available on Windows")
        self._winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        self._loaded = False
        self._volume = 1.0
        self._speed = 1.0
        self._poll_stop = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self.on_eos: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None

    def _mci(self, cmd: str) -> tuple[int, str]:
        buf = ctypes.create_unicode_buffer(512)
        err = self._winmm.mciSendStringW(cmd, buf, 511, 0)
        return int(err), buf.value

    def load(self, file_path: str, *, volume: float = 1.0, speed: float = 1.0) -> None:
        self.stop()
        safe = file_path.replace('"', "")
        err, _ = self._mci(f'open "{safe}" type mpegvideo alias {self._alias}')
        if err != 0:
            err, _ = self._mci(f'open "{safe}" alias {self._alias}')
        if err != 0:
            raise RuntimeError(f"MCI open failed (code {err})")
        self._loaded = True
        self._mci(f"set {self._alias} time format milliseconds")
        self.set_volume(volume)
        self.set_speed(speed)

    def _start_poller(self) -> None:
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._poll_stop.clear()

        def _poll() -> None:
            while not self._poll_stop.is_set() and self._loaded:
                err, mode = self._mci(f"status {self._alias} mode")
                if err == 0 and mode.strip().lower() == "stopped":
                    pos = self.get_position()
                    dur = self.get_duration()
                    if dur > 0 and pos >= dur - 0.15:
                        cb = self.on_eos
                        if cb:
                            cb()
                        break
                time.sleep(0.1)

        self._poll_thread = threading.Thread(target=_poll, name="nvgram-mci-poll", daemon=True)
        self._poll_thread.start()

    def play(self) -> None:
        if not self._loaded:
            return
        self._mci(f"play {self._alias}")
        self._start_poller()

    def pause(self) -> None:
        if self._loaded:
            self._mci(f"pause {self._alias}")

    def stop(self) -> None:
        self._poll_stop.set()
        if self._loaded:
            self._mci(f"stop {self._alias}")
            self._mci(f"close {self._alias}")
            self._loaded = False

    def seek(self, position_sec: float) -> bool:
        if not self._loaded:
            return False
        ms = max(0, int(position_sec * 1000))
        _, mode = self._mci(f"status {self._alias} mode")
        err, _ = self._mci(f"seek {self._alias} to {ms}")
        if mode.strip().lower() == "playing":
            self._mci(f"play {self._alias}")
        return err == 0

    def set_speed(self, speed: float) -> None:
        self._speed = max(0.25, min(4.0, float(speed)))
        if self._loaded:
            self._mci(f"set {self._alias} speed {int(self._speed * 1000)}")

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        if self._loaded:
            self._mci(f"setaudio {self._alias} volume to {int(self._volume * 1000)}")

    def get_position(self) -> float:
        if not self._loaded:
            return 0.0
        err, val = self._mci(f"status {self._alias} position")
        return max(0.0, int(val) / 1000.0) if err == 0 and val.strip().isdigit() else 0.0

    def get_duration(self) -> float:
        if not self._loaded:
            return 0.0
        err, val = self._mci(f"status {self._alias} length")
        return max(0.0, int(val) / 1000.0) if err == 0 and val.strip().isdigit() else 0.0

    def close(self) -> None:
        self.stop()


def create_native_player() -> NativePlayerBackend | None:
    """Create the best available OS-native media player backend, or None."""
    if sys.platform.startswith("linux") and GStreamerPlayer.is_available():
        return GStreamerPlayer()
    if sys.platform == "win32" and WindowsMciPlayer.is_available():
        return WindowsMciPlayer()
    return None
