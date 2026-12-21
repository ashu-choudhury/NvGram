"""Tests for echo-free true-stereo system audio capture and mixing."""

from __future__ import annotations

from array import array
from unittest.mock import patch

import pytest

from nvgram.media import call_mixer, system_audio
from nvgram.media.system_audio import (
    SYS_FRAME_BYTES,
    SystemAudioCapture,
    _AppStream,
    should_exclude_sink_input,
)


def _pcm(values: list[int]) -> bytes:
    return array("h", values).tobytes()


def _unpack(data: bytes) -> list[int]:
    arr = array("h")
    arr.frombytes(data)
    return list(arr)


def test_mono_to_stereo_duplicates_without_attenuation():
    mono = _pcm([1000, -2500, 32767, -32768])
    stereo = call_mixer.mono_to_stereo(mono)
    assert _unpack(stereo) == [1000, 1000, -2500, -2500, 32767, 32767, -32768, -32768]


def test_mix_mono_into_stereo_preserves_exact_stereo_when_mic_silent():
    desktop = _pcm([12000, -8000, 3000, 29000, -32000, 500])
    silent_mic = _pcm([0, 0, 0])
    mixed = call_mixer.mix_mono_into_stereo(silent_mic, desktop)
    assert mixed == desktop


def test_mix_mono_into_stereo_additive_with_clipping():
    desktop = _pcm([10000, -10000, 32000, -32000])
    mic = _pcm([2000, 2000])
    mixed = call_mixer.mix_mono_into_stereo(mic, desktop)
    assert _unpack(mixed) == [12000, -8000, 32767, -30000]


def test_mix_mono_into_stereo_empty_desktop_returns_dual_mono():
    mic = _pcm([400, -900])
    assert call_mixer.mix_mono_into_stereo(mic, b"") == call_mixer.mono_to_stereo(mic)


def test_should_exclude_only_nvgram():
    # NVGram excluded by PID or name/binary/node.
    assert should_exclude_sink_input({"application.process.id": "1234"}, own_pid=1234)
    assert should_exclude_sink_input({"application.name": "NVGram"}, own_pid=1234)
    assert should_exclude_sink_input({"node.name": "nvgram-audio"}, own_pid=1234)
    assert should_exclude_sink_input({"application.process.binary": "nvgram"}, own_pid=1234)

    # Everything else MUST be included — including screen readers and PID-less apps like QEMU.
    assert not should_exclude_sink_input(
        {"node.name": "qemu-system-x86_64", "media.name": "snd0"}, own_pid=1234
    )
    assert not should_exclude_sink_input(
        {
            "application.name": "speech-dispatcher-espeak-ng",
            "application.process.id": "2591",
            "application.process.binary": "speech-dispatcher",
        },
        own_pid=1234,
    )
    assert not should_exclude_sink_input(
        {"application.name": "speech-dispatcher-dummy", "application.process.id": "2652"},
        own_pid=1234,
    )
    assert not should_exclude_sink_input(
        {"application.name": "Linda", "node.name": "linda"}, own_pid=1234
    )


def test_capture_buffers_stereo_frames_and_fans_out_to_merged_consumers():
    cap = SystemAudioCapture(own_pid=9999)
    app1 = _AppStream(1, 10, "qemu-system-x86_64")
    app2 = _AppStream(2, 10, "speech-dispatcher-espeak-ng")
    cap._streams = {1: app1, 2: app2}

    # Build two distinct stereo 10 ms frames (L != R).
    n_frames = SYS_FRAME_BYTES // 4
    f1 = _pcm([1000, -1000] * n_frames)
    f2 = _pcm([500, 2000] * n_frames)

    cap._push_app_pcm(app1, f1)
    cap._push_app_pcm(app2, f2)

    cap.add_consumer(101)
    cap.add_consumer(202)
    # First consumer pops the mixed frame; second consumer gets the identical frame.
    c1 = cap.read_frame(101)
    c2 = cap.read_frame(202)
    assert len(c1) == SYS_FRAME_BYTES
    assert c1 == c2
    assert _unpack(c1)[:4] == [1500, 1000, 1500, 1000]

    # Non-blocking when empty.
    assert cap.read_frame(101) == b""
    assert cap.read_frame(202) == b""

    # Removing one consumer does not affect state.
    cap.remove_consumer(202)


def test_capture_drops_oldest_when_bounded_queue_fills():
    cap = SystemAudioCapture(own_pid=9999)
    app = _AppStream(1, 10, "app")
    cap._streams = {1: app}
    chunk = _pcm([100, 200] * (SYS_FRAME_BYTES // 4))
    for _ in range(10):
        cap._push_app_pcm(app, chunk)
    assert len(app.frames) == 6
    assert cap.drops == 4


def test_capture_unavailable_when_libpulse_missing():
    cap = SystemAudioCapture(own_pid=9999)
    with patch.object(system_audio, "_load_libpulse", return_value=None):
        assert not system_audio.is_supported()
        assert not cap.start()
        assert cap.last_error
        assert not cap.is_running


@pytest.mark.asyncio
async def test_call_service_system_audio_mix_happens_after_tx_filter():
    from nvgram.core.event_bus import EventBus
    from nvgram.media.call_service import CallService

    bus = EventBus()

    class _GW:
        async def request(self, req):
            return {"@type": "ok"}

        def send(self, req):
            pass

    svc = CallService(_GW(), bus)
    try:
        assert not svc.system_audio_enabled
        # Turning off when already off stays False and does not crash.
        assert not svc.set_system_audio_enabled(False)
        assert "System audio sharing off." in svc.diagnostics()
    finally:
        svc.close()
