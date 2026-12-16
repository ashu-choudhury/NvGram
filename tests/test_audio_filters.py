"""Reproducible signal-level checks. No sound server or real calls required."""

from array import array
import math
import random

import pytest

from nvgram.media import denoise
from nvgram.services.settings_service import SettingsService


def test_off_and_unavailable_bypass(monkeypatch):
    data = bytes(range(240)) * 4
    assert denoise.NoiseFilter(0).process(data) == data
    monkeypatch.setattr(denoise, "library", lambda: None)
    assert denoise.NoiseFilter(3).process(data) == data


@pytest.mark.skipif(denoise.library() is None, reason="Optional Linux SpeexDSP library")
def test_speex_suppresses_steady_noise_and_keeps_voice_band_signal():
    rng = random.Random(17)
    noise = array("h", (round(rng.gauss(0, 550)) for _ in range(96000)))
    tone = array("h", (int(7000 * math.sin(2 * math.pi * 440 * n / 48000)) for n in range(4800)))
    data = (noise + tone).tobytes()
    dsp = denoise.NoiseFilter(2)
    assert dsp.level == 2
    assert dsp.process(b"short") == b"short"
    result = array("h", dsp.process(data))
    assert len(result) * 2 == len(data)
    assert sum(x * x for x in result[48000:96000]) < sum(x * x for x in noise[48000:]) / 5
    assert max(result[96480:]) > 3500


def test_star_and_audio_preferences_are_persistent_and_account_scoped(tmp_path):
    settings = SettingsService(None, tmp_path)
    settings.prefs.mic_noise_level = 3
    settings.prefs.speaker_noise_level = 0
    settings.set_star(1, (-5, 42), True)
    settings.set_star(1, (-5, 42), True)
    loaded = SettingsService(None, tmp_path)
    assert loaded.stars(1) == [(-5, 42)]
    assert not loaded.stars(2)
    assert (loaded.prefs.mic_noise_level, loaded.prefs.speaker_noise_level) == (3, 0)
    loaded.set_star(1, (-5, 42), False)
    assert not SettingsService(None, tmp_path).stars(1)


@pytest.mark.asyncio
async def test_connection_sound_not_repeated_by_media_updates():
    from unittest.mock import AsyncMock
    from nvgram.core.event_bus import EventBus
    from nvgram.core.events import CallStateChanged
    from nvgram.media.audio_service import AudioService

    audio = AudioService(EventBus())
    audio.play_sound = AsyncMock()
    ready = CallStateChanged(1, 42, "callStateReady", False, False)
    await audio._on_call_state(ready)
    await audio._on_call_state(ready)
    audio.play_sound.assert_awaited_once_with("call_connect.mp3")
    audio.close()
