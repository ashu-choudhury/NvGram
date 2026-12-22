"""Reproducible signal-level checks. No sound server or real calls required."""

from array import array
import math
import random
import subprocess
import sys
import types
from pathlib import Path

import pytest


class _Any:
    """Permissive stand-in used only when a native dependency is absent."""

    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, *args, **kwargs):
        return _Any()

    def __getattr__(self, name):
        return _Any()

    def __iter__(self):
        return iter(())


def _stub_absent_audio_dependencies() -> None:
    """Let the audio module import where PortAudio or the ntgcalls wheel is missing.

    audio_service imports sounddevice directly and ntgcalls through call_service.
    On a machine without libportaudio or the native wheel, importing it raises
    before any test can run, so these tests could not run at all there. The real
    modules are used whenever they import cleanly, which is what happens in CI.
    """
    for name in ("sounddevice", "ntgcalls"):
        try:
            __import__(name)
        except Exception:
            module = types.ModuleType(name)
            module.__getattr__ = lambda attribute: _Any()  # type: ignore[attr-defined]
            sys.modules[name] = module


_stub_absent_audio_dependencies()

from nvgram.media import denoise  # noqa: E402 - after the stub, so the import cannot fail
from nvgram.services.settings_service import SettingsService  # noqa: E402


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


def test_chunked_pcm_read_seek_and_instant_pause_resume():
    from types import SimpleNamespace
    from nvgram.core.event_bus import EventBus
    from nvgram.media.audio_service import AudioService

    audio = AudioService(EventBus(), earcons_enabled=False)
    # Append multiple chunks (simulating progressive ffmpeg reads)
    c1 = b"\x01\x00" * 24000  # 1.0s at 48kHz s16le
    c2 = b"\x02\x00" * 24000  # 1.0s
    c3 = b"\x03\x00" * 24000  # 1.0s
    audio._append_pcm_chunk(c1)
    audio._append_pcm_chunk(c2)
    audio._append_pcm_chunk(c3)
    audio._decode_finished = True
    audio._play_msg_id = 77

    # Mock an active PortAudio stream to verify pause/resume keeps it open
    closed = []
    fake_stream = SimpleNamespace(active=True, stop=lambda: None, close=lambda: closed.append(True))
    audio._play_stream = fake_stream
    audio._play_state = "playing"

    assert audio.loaded_message_id == 77
    assert audio.toggle_loaded_playback() == "paused"
    assert audio.loaded_message_id == 77
    assert audio.playing_message_id is None
    assert closed == []  # Stream stayed open across pause

    assert audio.toggle_loaded_playback() == "playing"
    assert audio.playing_message_id == 77
    assert closed == []

    # Sequential read across chunk boundary (c1 -> c2)
    out = bytearray(100000)
    with audio._play_lock:
        written, finished = audio._read_pcm_into(memoryview(out), 100000)
    assert written == 100000
    assert finished is False
    assert bytes(out[:4]) == b"\x01\x00\x01\x00"
    assert bytes(out[48000:48004]) == b"\x02\x00\x02\x00"
    assert bytes(out[96000:96004]) == b"\x03\x00\x03\x00"

    # Seek backward 0.5s and verify exact chunk cursor
    assert audio.seek_relative(-0.5) is True
    assert audio._play_offset == 100000 - 48000
    out2 = bytearray(4)
    with audio._play_lock:
        audio._read_pcm_into(memoryview(out2), 4)
    assert bytes(out2) == b"\x02\x00\x02\x00"
    audio.stop_playback()
    assert closed == [True]
    audio.close()


@pytest.mark.asyncio
async def test_native_player_volume_seek_and_mpris_controls(tmp_path):
    from nvgram.core.event_bus import EventBus
    from nvgram.media.audio_service import AudioService

    class _FakeNative:
        def __init__(self):
            self.on_eos = None
            self.on_error = None
            self.state = "stopped"
            self.volume = 1.0
            self.speed = 1.0
            self.pos = 0.0
            self.dur = 100.0
            self.loaded = ""

        def load(self, path, *, volume=1.0, speed=1.0):
            self.loaded = path
            self.volume = volume
            self.speed = speed
            self.pos = 0.0

        def play(self):
            self.state = "playing"

        def pause(self):
            self.state = "paused"

        def stop(self):
            self.state = "stopped"

        def seek(self, position_sec):
            self.pos = position_sec
            return True

        def set_speed(self, speed):
            self.speed = speed

        def set_volume(self, volume):
            self.volume = volume

        def get_position(self):
            return self.pos

        def get_duration(self):
            return self.dur

        def close(self):
            self.state = "closed"

    media_file = tmp_path / "song.mp3"
    media_file.write_bytes(b"ID3" + b"\x00" * 100)

    audio = AudioService(EventBus(), earcons_enabled=False)
    fake = _FakeNative()
    audio._native_player = fake

    nav_events = []
    audio.bind_media_controls(
        on_next=lambda: nav_events.append("next"),
        on_previous=lambda: nav_events.append("prev"),
    )

    state = await audio.toggle_streaming_playback(
        42, 0, initial_path=str(media_file), is_completed=True, title="Test Song", artist="Artist"
    )
    assert state == "playing"
    assert fake.state == "playing"

    # Volume & seek
    assert audio.set_volume(0.6) == pytest.approx(0.6)
    assert fake.volume == pytest.approx(0.6)
    assert audio.seek_to(50.0) is True
    assert fake.pos == pytest.approx(50.0)
    assert audio.seek_relative(10.0) is True
    assert fake.pos == pytest.approx(60.0)

    # MPRIS method dispatch (simulating Bluetooth headset / desktop widget)
    assert audio._mpris is not None
    audio._mpris._handle_method("org.mpris.MediaPlayer2.Player", "PlayPause", ())
    assert audio._play_state == "paused"
    assert fake.state == "paused"
    audio._mpris._handle_method("org.mpris.MediaPlayer2.Player", "Play", ())
    assert audio._play_state == "playing"
    assert fake.state == "playing"
    audio._mpris._handle_method("org.mpris.MediaPlayer2.Player", "Next", ())
    audio._mpris._handle_method("org.mpris.MediaPlayer2.Player", "Previous", ())
    assert nav_events == ["next", "prev"]

    audio.close()


def test_global_media_bar_controls_and_visibility():
    wx = pytest.importorskip("wx")
    from nvgram.core.event_bus import EventBus
    from nvgram.core.events import PlaybackStateChanged
    from nvgram.media.audio_service import AudioService
    from nvgram.ui.media_bar import GlobalMediaBar

    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    audio = AudioService(EventBus(), earcons_enabled=False)
    audio._play_msg_id = 10
    audio._play_state = "playing"
    audio._play_duration_hint = 100.0
    audio.get_position_and_duration = lambda: (25.0, 100.0)  # type: ignore[method-assign]
    seeked = []
    audio.seek_to = lambda sec: seeked.append(sec) or True  # type: ignore[method-assign]

    layout_calls = []
    bar = GlobalMediaBar(
        frame,
        audio_svc=audio,
        on_previous=lambda: None,
        on_next=lambda: None,
        on_layout_changed=lambda: layout_calls.append(True),
    )
    assert not bar.IsShown()

    bar.handle_playback_state(
        PlaybackStateChanged(10, "playing", title="Track 1", duration_sec=100.0, position_sec=25.0, volume=0.8)
    )
    assert bar.IsShown()
    assert bar._play_pause_btn.GetLabel() == "&Pause"
    assert bar._seek_slider.GetValue() == 25
    assert bar._vol_slider.GetValue() == 80

    bar.seek_percent(50)
    bar.seek_percent(90)
    assert seeked == [50.0, 90.0]
    assert bar._seek_slider.GetName() == "Position percentage"
    assert bar._vol_slider.GetName() == "Volume percentage"

    bar.handle_playback_state(PlaybackStateChanged(10, "paused", title="Track 1"))
    assert bar._play_pause_btn.GetLabel() == "&Play"

    bar.handle_playback_state(PlaybackStateChanged(10, "stopped"))
    assert not bar.IsShown()

    frame.Destroy()
    audio.close()


def test_global_call_bar_incoming_active_and_group():
    wx = pytest.importorskip("wx")
    from types import SimpleNamespace
    from nvgram.media.call_service import CallSession, GroupCallSession
    from nvgram.ui.call_bar import GlobalCallBar

    app = wx.App.Get() or wx.App(False)
    frame = wx.Frame(None)
    calls_dict = {}
    gcs_dict = {}
    call_svc = SimpleNamespace(calls=calls_dict, group_calls=gcs_dict, active_call_id=None)
    client = SimpleNamespace(users={42: {"first_name": "Alice", "last_name": ""}})

    bar = GlobalCallBar(
        frame,
        call_svc=call_svc,  # type: ignore[arg-type]
        client=client,
        on_answer=lambda _cid: None,
        on_decline=lambda _cid: None,
        on_open_call=lambda _cid, _gc: None,
        on_toggle_mute=lambda _cid, _gc: None,
        on_hang_up=lambda _cid, _gc: None,
        on_layout_changed=lambda: None,
    )
    assert not bar.IsShown()

    calls_dict[1] = CallSession(call_id=1, user_id=42, is_video=False, is_outgoing=False, state="callStatePending")
    bar.refresh()
    assert bar.IsShown()
    assert "Incoming call from Alice" in bar._status_lbl.GetLabel()
    assert bar._answer_btn.IsShown()
    assert bar._decline_btn.IsShown()

    calls_dict[1].state = "callStateReady"
    bar.refresh()
    assert "In call with Alice" in bar._status_lbl.GetLabel()
    assert not bar._answer_btn.IsShown()
    assert bar._mute_btn.IsShown()

    calls_dict.clear()
    gcs_dict[99] = GroupCallSession(group_call_id=99, chat_id=-1)
    bar.refresh()
    assert "Group Call" in bar._status_lbl.GetLabel()

    gcs_dict.clear()
    bar.refresh()
    assert not bar.IsShown()
    frame.Destroy()


def test_decode_gives_up_when_ffmpeg_hangs(monkeypatch):
    """A hanging ffmpeg used to block the decode thread for as long as it liked."""
    from nvgram.media import audio_service

    def _hang(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1)

    monkeypatch.setattr(audio_service.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(audio_service.subprocess, "run", _hang)

    assert audio_service.AudioService._decode_to_pcm_sync("/tmp/clip.mp3") == b""


def test_encode_falls_back_to_wav_when_ffmpeg_hangs(monkeypatch):
    """A recording must not be lost because the encoder stopped responding."""
    from nvgram.media import audio_service

    def _hang(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1)

    monkeypatch.setattr(audio_service.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(audio_service.subprocess, "run", _hang)

    path = audio_service.AudioService._encode_audio_sync([b"\x00\x00" * 480], 48000)

    assert path.endswith(".wav"), "the recording should fall back to WAV, not vanish"
    assert Path(path).is_file()
