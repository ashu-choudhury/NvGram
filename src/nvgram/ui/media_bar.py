"""Global top media player bar for NVGram."""

from __future__ import annotations

from collections.abc import Callable

import wx

from nvgram.core.events import PlaybackStateChanged
from nvgram.media.audio_service import AudioService


def _fmt_time(seconds: float) -> str:
    sec = max(0, int(seconds))
    mins, rem = divmod(sec, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{rem:02d}"
    return f"{mins:02d}:{rem:02d}"


class GlobalMediaBar(wx.Panel):
    """Accessible global media player bar docked at the top of MainFrame."""

    def __init__(
        self,
        parent: wx.Window,
        *,
        audio_svc: AudioService,
        on_previous: Callable[[], None],
        on_next: Callable[[], None],
        on_layout_changed: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._audio_svc = audio_svc
        self._on_previous = on_previous
        self._on_next = on_next
        self._on_layout_changed = on_layout_changed
        self._dragging_seek = False
        self._current_title = "NVGram Audio"
        self._last_title_text = ""

        self.SetName("Global Media Player")

        outer = wx.BoxSizer(wx.HORIZONTAL)

        self._title_lbl = wx.StaticText(self, label="Audio: 00:00 / 00:00")
        self._title_lbl.SetMinSize((200, -1))
        outer.Add(self._title_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 8)

        self._prev_btn = wx.Button(self, label="&Prev", size=(64, -1))
        self._prev_btn.SetName("Previous audio")
        self._play_pause_btn = wx.Button(self, label="&Pause", size=(74, -1))
        self._play_pause_btn.SetName("Pause playback")
        self._next_btn = wx.Button(self, label="&Next", size=(64, -1))
        self._next_btn.SetName("Next audio")

        outer.Add(self._prev_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        outer.Add(self._play_pause_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        outer.Add(self._next_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

        seek_lbl = wx.StaticText(self, label="Position:")
        self._seek_slider = wx.Slider(
            self,
            value=0,
            minValue=0,
            maxValue=100,
            size=(170, -1),
            style=wx.SL_HORIZONTAL | wx.SL_VALUE_LABEL,
        )
        self._seek_slider.SetName("Position percentage")
        self._seek_slider.SetLineSize(5)
        self._seek_slider.SetPageSize(10)

        outer.Add(seek_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        outer.Add(self._seek_slider, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

        raw_vol = getattr(audio_svc, "volume", 1.0)
        init_vol = float(raw_vol) if isinstance(raw_vol, (int, float)) else 1.0
        raw_spd = getattr(audio_svc, "playback_speed", 1.0)
        init_spd = float(raw_spd) if isinstance(raw_spd, (int, float)) else 1.0

        vol_lbl = wx.StaticText(self, label="Volume:")
        self._vol_slider = wx.Slider(
            self,
            value=max(0, min(100, int(round(init_vol * 100)))),
            minValue=0,
            maxValue=100,
            size=(110, -1),
            style=wx.SL_HORIZONTAL | wx.SL_VALUE_LABEL,
        )
        self._vol_slider.SetName("Volume percentage")
        self._vol_slider.SetLineSize(5)
        self._vol_slider.SetPageSize(10)
        outer.Add(vol_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        outer.Add(self._vol_slider, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

        self._speed_btn = wx.Button(self, label=f"{init_spd}x", size=(56, -1))
        self._speed_btn.SetName("Playback speed")
        self._stop_btn = wx.Button(self, label="S&top", size=(64, -1))
        self._stop_btn.SetName("Stop playback")
        outer.Add(self._speed_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        outer.Add(self._stop_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)

        self.SetSizer(outer)

        self._prev_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_previous())
        self._play_pause_btn.Bind(wx.EVT_BUTTON, self._on_toggle_play_pause)
        self._next_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_next())
        self._seek_slider.Bind(wx.EVT_SCROLL_THUMBTRACK, self._on_seek_track)
        self._seek_slider.Bind(wx.EVT_SCROLL_THUMBRELEASE, self._on_seek_release)
        self._seek_slider.Bind(wx.EVT_SLIDER, self._on_seek_slider)
        self._vol_slider.Bind(wx.EVT_SLIDER, self._on_volume_slider)
        self._speed_btn.Bind(wx.EVT_BUTTON, self._on_speed)
        self._stop_btn.Bind(wx.EVT_BUTTON, lambda _e: self._audio_svc.stop_playback())

        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_tick, self._timer)
        self.Hide()

    def _on_toggle_play_pause(self, _event: wx.Event) -> None:
        self._audio_svc.toggle_loaded_playback()

    def _on_seek_track(self, _event: wx.ScrollEvent) -> None:
        self._dragging_seek = True

    def _on_seek_release(self, _event: wx.ScrollEvent) -> None:
        self._dragging_seek = False
        self.seek_percent(self._seek_slider.GetValue())

    def _on_seek_slider(self, _event: wx.CommandEvent) -> None:
        if not self._dragging_seek:
            self.seek_percent(self._seek_slider.GetValue())

    def seek_percent(self, pct: int) -> None:
        pct = max(0, min(100, int(pct)))
        _, dur = self._audio_svc.get_position_and_duration()
        if dur > 0:
            self._audio_svc.seek_to((pct / 100.0) * dur)
        if self._seek_slider.GetValue() != pct:
            self._seek_slider.SetValue(pct)
        self._refresh_progress()

    def _on_volume_slider(self, _event: wx.CommandEvent) -> None:
        vol = self._vol_slider.GetValue() / 100.0
        self._audio_svc.set_volume(vol)

    def _on_speed(self, _event: wx.Event) -> None:
        spd = self._audio_svc.cycle_playback_speed()
        self._speed_btn.SetLabel(f"{spd}x")

    def _on_tick(self, _event: wx.TimerEvent) -> None:
        self._refresh_progress()

    def _refresh_progress(self) -> None:
        pos, dur = self._audio_svc.get_position_and_duration()
        time_str = f"{_fmt_time(pos)} / {_fmt_time(dur)}" if dur > 0 else _fmt_time(pos)
        label_text = f"{self._current_title} ({time_str})"
        if label_text != self._last_title_text:
            self._last_title_text = label_text
            self._title_lbl.SetLabel(label_text)
        if not self._dragging_seek and not self._seek_slider.HasFocus() and dur > 0:
            pct = max(0, min(100, int(round((pos / dur) * 100))))
            if self._seek_slider.GetValue() != pct:
                self._seek_slider.SetValue(pct)

    def handle_playback_state(self, event: PlaybackStateChanged) -> None:
        if event.title:
            self._current_title = event.title
        self._speed_btn.SetLabel(f"{event.speed}x")
        vol_pct = max(0, min(100, int(round(event.volume * 100))))
        if not self._vol_slider.HasFocus() and self._vol_slider.GetValue() != vol_pct:
            self._vol_slider.SetValue(vol_pct)

        if event.state == "playing":
            self._play_pause_btn.SetLabel("&Pause")
            self._play_pause_btn.SetName("Pause playback")
            if not self.IsShown():
                self.Show()
                self._on_layout_changed()
            if not self._timer.IsRunning():
                self._timer.Start(500)
            self._refresh_progress()
        elif event.state == "paused":
            self._play_pause_btn.SetLabel("&Play")
            self._play_pause_btn.SetName("Resume playback")
            self._timer.Stop()
            if not self.IsShown():
                self.Show()
                self._on_layout_changed()
            self._refresh_progress()
        else:
            self._timer.Stop()
            if self.IsShown():
                self.Hide()
                self._on_layout_changed()
