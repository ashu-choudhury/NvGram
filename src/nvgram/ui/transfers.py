"""Non-modal download controls for files observed during this session."""
from pathlib import Path
import wx
from nvgram.core.events import SpeechAnnounceRequested
from nvgram.core.user_message import plain


def describe_transfer(progress, name):
    size = progress.downloaded_size
    total = progress.expected_size
    state = "Complete" if progress.is_downloading_completed else (
        "Downloading" if progress.is_downloading_active else "Paused or interrupted")
    amount = f"{size / 1048576:.2f} MB"
    if total:
        amount += f" of {total / 1048576:.2f} MB ({min(100, size*100//total)}%)"
    return f"{name} — {state} — {amount}"


class Transfers(wx.Frame):
    def __init__(self, frame):
        super().__init__(frame, title="Downloads this session", size=(660, 390))
        self.main = frame
        self.entries = frame._conv_panel._msg_list._model.file_progress
        self.names = frame._conv_panel.download_names
        self.keys = []
        self.pending = set()
        self.dismissed = set()
        panel = wx.Panel(self)
        box = wx.BoxSizer(wx.VERTICAL)
        self.status = wx.StaticText(panel, label="Downloads are stored in Telegram's local cache.")
        box.Add(self.status,0,wx.ALL,10)
        self.list = wx.ListBox(panel, name="Session downloads")
        self.list.Bind(wx.EVT_LISTBOX, self.select)
        box.Add(self.list,1,wx.ALL|wx.EXPAND,10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.action = wx.Button(panel,label="Pause")
        self.action.Bind(wx.EVT_BUTTON,self.toggle)
        row.Add(self.action,0,wx.RIGHT,6)
        for name,callback in (("&Read progress",self.read),("Clear &completed",self.clear),("&Close",lambda e:self.Close())):
            button = wx.Button(panel,label=name)
            button.Bind(wx.EVT_BUTTON,callback)
            row.Add(button,0,wx.RIGHT,6)
        box.Add(row,0,wx.ALL,10)
        panel.SetSizer(box)
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER,self.refresh,self.timer)
        self.timer.Start(1000)
        self.refresh()

    def current(self):
        i = self.list.GetSelection()
        return self.keys[i] if 0 <= i < len(self.keys) else None

    def refresh(self,event=None):
        selected = self.current()
        for fid,p in self.entries.items():
            if p.is_downloading_active:
                self.dismissed.discard(fid)
        keys = [fid for fid,p in self.entries.items() if fid not in self.dismissed and
                (fid in self.names or fid in self.keys or p.is_downloading_active)]
        labels = [describe_transfer(self.entries[k],self.names.get(k) or Path(self.entries[k].local_path).name or f"File {k}") for k in keys]
        if keys != self.keys:
            self.keys = keys
            self.list.Set(labels)
            if keys:
                self.list.SetSelection(keys.index(selected) if selected in keys else 0)
        else:
            for i,label in enumerate(labels):
                if self.list.GetString(i) != label:
                    self.list.SetString(i,label)
        self.select()

    def select(self,event=None):
        fid = self.current()
        p = self.entries.get(fid)
        self.action.Enable(bool(p and not p.is_downloading_completed and fid not in self.pending))
        self.action.SetLabel("Pause" if p and p.is_downloading_active else "&Resume")

    def read(self,event):
        text = self.list.GetStringSelection() or "No downloads."
        self.main._bus.publish_soon(SpeechAnnounceRequested(text,True))

    def clear(self,event):
        self.dismissed.update(k for k in self.keys if self.entries[k].is_downloading_completed)
        self.refresh()

    def toggle(self,event):
        fid = self.current()
        if not fid or not self.action.IsEnabled():
            return
        self.pending.add(fid)
        self.select()
        service = self.main._msg_svc
        method = service.pause_download if self.entries[fid].is_downloading_active else service.start_download_file
        future = self.main._run_async(method(fid))
        future.add_done_callback(lambda f:wx.CallAfter(self.finished,fid,f))

    def finished(self,fid,future):
        if not self or self.IsBeingDeleted():
            return
        self.pending.discard(fid)
        try:
            future.result()
            self.status.SetLabel("Request accepted. Progress updates automatically.")
        except Exception as exc:
            self.status.SetLabel(f"Transfer request failed. {plain(exc)}")
        self.refresh()
