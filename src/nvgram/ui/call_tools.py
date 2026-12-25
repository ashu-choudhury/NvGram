"""Accessible call settings, live diagnostics and Telegram call history."""

from datetime import datetime

import wx

from nvgram.core.events import SpeechAnnounceRequested
from nvgram.media.denoise import LEVELS, library
from nvgram.ui.message_formatting import format_call_summary


class CallAudioDialog(wx.Dialog):
    def __init__(self, parent, calls, settings, bus):
        super().__init__(parent, title="Call audio")
        self.calls, self.settings, self.bus = calls, settings, bus
        root = wx.BoxSizer(wx.VERTICAL)
        available = library() is not None
        text = (
            "SpeexDSP noise reduction for private and group calls."
            if available
            else "Filtering unavailable. On Linux Mint install libspeexdsp1 and restart NVGram."
        )
        root.Add(wx.StaticText(self, label=text), 0, wx.ALL, 10)
        self.choices = []
        for name, level in zip(("Microphone", "Incoming audio"), calls.noise_levels):
            root.Add(wx.StaticText(self, label=name), 0, wx.LEFT, 10)
            choice = wx.Choice(self, choices=list(LEVELS), name=name + " noise reduction")
            choice.SetSelection(level if available and level in range(len(LEVELS)) else 0)
            choice.Enable(available)
            root.Add(choice, 0, wx.EXPAND | wx.ALL, 10)
            self.choices.append(choice)
        root.Add(wx.StaticText(self, label="Current call diagnostics:"), 0, wx.LEFT | wx.TOP, 10)
        self.stats = wx.ListBox(
            self,
            size=(460, 120),
            name="Current call diagnostics",
        )
        self._set_stats_text(calls.diagnostics())
        root.Add(self.stats, 1, wx.ALL | wx.EXPAND, 10)
        refresh = wx.Button(self, label="Read current diagnostics")
        refresh.Bind(wx.EVT_BUTTON, self._refresh)
        root.Add(refresh, 0, wx.LEFT, 10)
        root.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.EXPAND, 10)
        self.Bind(wx.EVT_BUTTON, self._save, id=wx.ID_OK)
        self.SetSizerAndFit(root)

    def _set_stats_text(self, text: str) -> None:
        lines = [line for line in (text or "").splitlines() if line.strip()] or ["No active diagnostics."]
        self.stats.Set(lines)
        if lines:
            self.stats.SetSelection(0)

    def _refresh(self, event):
        text = self.calls.diagnostics()
        self._set_stats_text(text)
        self.bus.publish_soon(SpeechAnnounceRequested(text, True))

    def _save(self, event):
        if library() is not None:
            mic, speaker = (choice.GetSelection() for choice in self.choices)
            prefs = self.settings.prefs
            old = prefs.mic_noise_level, prefs.speaker_noise_level
            prefs.mic_noise_level, prefs.speaker_noise_level = mic, speaker
            try:
                self.settings.save_prefs()
            except OSError:
                prefs.mic_noise_level, prefs.speaker_noise_level = old
                wx.MessageBox("Could not save call audio settings.", "Call audio", parent=self)
                return
            self.calls.set_noise_levels(mic, speaker)
            self.bus.publish_soon(
                SpeechAnnounceRequested(
                    f"Microphone filter {LEVELS[mic]}, incoming filter {LEVELS[speaker]}.", True
                )
            )
        self.EndModal(wx.ID_OK)


class CallHistory(wx.Frame):
    def __init__(self, parent):
        super().__init__(parent, title="Call history", size=(680, 440))
        self.main = parent
        self.rows = []
        self.offset = ""
        self.generation = 0
        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)
        self.missed = wx.CheckBox(panel, label="&Missed and declined only")
        self.missed.Bind(wx.EVT_CHECKBOX, lambda e: self.load())
        root.Add(self.missed, 0, wx.ALL, 8)
        self.list = wx.ListBox(panel, name="Calls, newest first")
        self.list.Bind(wx.EVT_LISTBOX, self.select)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.open_chat)
        root.Add(self.list, 1, wx.EXPAND | wx.ALL, 8)
        self.status = wx.StaticText(panel)
        root.Add(self.status, 0, wx.LEFT, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        controls = []
        for label, handler in (
            ("Call &back", self.redial),
            ("&Open chat", self.open_chat),
            ("&Older calls", lambda e: self.load(self.offset)),
            ("&Refresh", lambda e: self.load()),
            ("&Close", lambda e: self.Close()),
        ):
            button = wx.Button(panel, label=label)
            button.Bind(wx.EVT_BUTTON, handler)
            controls.append(button)
            buttons.Add(button, 0, wx.ALL, 4)
        self.call, self.open, self.more = controls[:3]
        root.Add(buttons, 0, wx.ALL, 4)
        panel.SetSizer(root)
        self.load()

    def load(self, offset=""):
        self.generation += 1
        generation = self.generation
        if not offset:
            self.rows.clear()
            self.list.Clear()
            self.select()
        self.more.Disable()
        self.status.SetLabel("Loading calls…")
        future = self.main._run_async(self.main._call_svc.history(offset, self.missed.GetValue()))
        future.add_done_callback(lambda f: wx.CallAfter(self.loaded, generation, offset, f))

    def loaded(self, generation, offset, future):
        if not self or self.IsBeingDeleted() or generation != self.generation:
            return
        try:
            page = future.result()
        except Exception:
            self.more.Enable(bool(offset))
            self.report("Could not load calls. Try again.")
            return
        start = len(self.rows)
        for msg in page.get("messages", []):
            cid = msg["chat_id"]
            name = self.main._client.chats.get(cid, {}).get("title") or f"Chat {cid}"
            content = msg["content"]
            kind = (
                format_call_summary(content, is_outgoing=msg.get("is_outgoing", False))
                if content["@type"] == "messageCall"
                else "Group call"
            )
            date = datetime.fromtimestamp(msg["date"]).strftime("%d %b %Y %H:%M")
            self.rows.append(msg)
            self.list.Append(f"{name} — {kind} — {date}")
        self.offset = page.get("next_offset", "")
        self.more.Enable(bool(self.offset and self.offset != offset))
        if len(self.rows) > start:
            self.list.SetSelection(start)
            self.list.SetFocus()
        self.select()
        self.report(f"{len(self.rows)} calls loaded." if self.rows else "No calls found.")

    def report(self, text):
        self.status.SetLabel(text)
        self.main._bus.publish_soon(SpeechAnnounceRequested(text, False))

    def selected(self):
        index = self.list.GetSelection()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def select(self, event=None):
        msg = self.selected()
        self.open.Enable(bool(msg))
        self.call.Enable(bool(self.peer(msg)))

    def peer(self, msg):
        if not msg or msg["content"]["@type"] != "messageCall":
            return None
        cid = msg["chat_id"]
        chat = self.main._client.chats.get(cid, {})
        kind = chat.get("type", {})
        if (
            kind.get("@type") == "chatTypePrivate"
            and kind.get("user_id")
            and self.main._chat_svc.can_start_or_join_call(cid)
        ):
            return kind
        return None

    def redial(self, event):
        msg = self.selected()
        peer = self.peer(msg)
        if peer:
            self.main._start_voice_call(msg["chat_id"], True, peer)

    def open_chat(self, event):
        msg = self.selected()
        if msg:
            self.main.open_chat_by_id(msg["chat_id"], message_id=msg["id"])
            self.Close()
