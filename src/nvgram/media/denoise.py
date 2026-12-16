"""Optional local SpeexDSP preprocessing for 10 ms mono PCM16 call frames."""

import ctypes as ct
import logging
import sys
import weakref
from functools import lru_cache

RATE = 48000
SAMPLES = RATE // 100
FRAME_BYTES = SAMPLES * 2
LEVELS = ("Off", "Light", "Balanced", "Strong")
SUPPRESSION_DB = (0, -9, -16, -24)
_PCM = ct.c_int16 * SAMPLES
_SET_DENOISE = 0
_SET_NOISE_SUPPRESS = 18


@lru_cache(maxsize=1)
def library():
    if not sys.platform.startswith("linux"):
        return None
    try:
        lib = ct.CDLL("libspeexdsp.so.1")
        lib.speex_preprocess_state_init.argtypes = [ct.c_int, ct.c_int]
        lib.speex_preprocess_state_init.restype = ct.c_void_p
        lib.speex_preprocess_state_destroy.argtypes = [ct.c_void_p]
        lib.speex_preprocess_state_destroy.restype = None
        lib.speex_preprocess_ctl.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p]
        lib.speex_preprocess_run.argtypes = [ct.c_void_p, ct.POINTER(ct.c_int16)]
        return lib
    except (OSError, AttributeError):
        logging.getLogger(__name__).warning("SpeexDSP unavailable, using unfiltered audio")
        return None


class NoiseFilter:
    """Each direction owns independent noise estimates. Never share across calls."""

    def __init__(self, level: int):
        self.level = 0
        self._lib = library() if level else None
        if self._lib is None or not 0 < level < len(LEVELS):
            return
        state = self._lib.speex_preprocess_state_init(SAMPLES, RATE)
        if not state:
            return
        weakref.finalize(self, self._lib.speex_preprocess_state_destroy, state)
        for option, value in ((_SET_DENOISE, 1), (_SET_NOISE_SUPPRESS, SUPPRESSION_DB[level])):
            if self._lib.speex_preprocess_ctl(state, option, ct.byref(ct.c_int(value))) != 0:
                return
        self._state = state
        self.level = level

    def process(self, data: bytes) -> bytes:
        if not self.level or not data or len(data) % FRAME_BYTES:
            return data
        output = bytearray(data)
        for offset in range(0, len(data), FRAME_BYTES):
            self._lib.speex_preprocess_run(self._state, _PCM.from_buffer(output, offset))
        return bytes(output)
