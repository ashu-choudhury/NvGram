"""Local stars point to Telegram messages. No message bodies are saved."""

import wx

from nvgram.ui.message_formatting import format_message_body


class StarredDialog(wx.Dialog):
    def __init__(self, parent, account):
        super().__init__(parent, title="Starred messages on this device", size=(560, 400))
        self.main = parent
        self.account = account
        self.rows = parent._settings_svc.stars(account)
        self.target = None
        root = wx.BoxSizer(wx.VERTICAL)
        self.list = wx.ListBox(self, name="Starred messages, newest first")
        for cid, mid in self.rows:
            title = parent._client.chats.get(cid, {}).get("title") or f"Chat {cid}"
            self.list.Append(f"{title} — Message {mid}")
        root.Add(self.list, 1, wx.ALL | wx.EXPAND, 8)
        root.Add(wx.StaticText(self, label="Selected message preview:"), 0, wx.LEFT | wx.RIGHT, 8)
        self.preview = wx.ListBox(
            self, name="Selected message", size=(-1, 110)
        )
        self._preview_text = ""
        self.preview.Bind(wx.EVT_KEY_DOWN, self._on_preview_key)
        root.Add(self.preview, 0, wx.ALL | wx.EXPAND, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.open_button = wx.Button(self, label="Open message")
        self.remove = wx.Button(self, label="Remove star")
        for button in (self.open_button, self.remove, wx.Button(self, wx.ID_CANCEL, "Close")):
            buttons.Add(button, 0, wx.ALL, 6)
        root.Add(buttons)
        self.SetSizer(root)
        self.list.Bind(wx.EVT_LISTBOX, self.select)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.open)
        self.open_button.Bind(wx.EVT_BUTTON, self.open)
        self.remove.Bind(wx.EVT_BUTTON, self.unstar)
        if self.rows:
            self.list.SetSelection(0)
        self.select()

    def current(self):
        index = self.list.GetSelection()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def _set_preview_text(self, text: str) -> None:
        self._preview_text = text or ""
        lines = [line for line in self._preview_text.splitlines() if line.strip()] or [self._preview_text.strip() or "(Empty message)"]
        self.preview.Set(lines)
        if lines:
            self.preview.SetSelection(0)

    def _on_preview_key(self, event: wx.KeyEvent) -> None:
        if event.ControlDown() and event.GetKeyCode() == ord("C") and self._preview_text:
            if wx.TheClipboard.Open():
                try:
                    wx.TheClipboard.SetData(wx.TextDataObject(self._preview_text))
                finally:
                    wx.TheClipboard.Close()
            return
        event.Skip()

    def select(self, event=None):
        target = self.current()
        self.open_button.Disable()
        self.remove.Enable(bool(target))
        if not target:
            self._set_preview_text("No starred messages. Use Ctrl+Shift+B on a message.")
            return
        self._set_preview_text("Loading message…")
        future = self.main._run_async(self.main._msg_svc.get_message(*target))
        future.add_done_callback(lambda f: wx.CallAfter(self.loaded, target, f))

    def loaded(self, target, future):
        if not self or self.IsBeingDeleted() or self.current() != target:
            return
        try:
            msg = future.result()
        except Exception:
            self._set_preview_text("Message unavailable. You can remove this star.")
            return
        self._set_preview_text(format_message_body(msg))
        self.open_button.Enable()

    def open(self, event):
        if self.open_button.IsEnabled() and self.current():
            self.target = self.current()
            self.EndModal(wx.ID_OK)

    def unstar(self, event):
        index = self.list.GetSelection()
        if not self.current():
            return
        try:
            self.main._settings_svc.set_star(self.account, self.current(), False)
        except OSError:
            wx.MessageBox("Could not remove star.", "Starred messages", parent=self)
            return
        self.rows.pop(index)
        self.list.Delete(index)
        if self.rows:
            self.list.SetSelection(min(index, len(self.rows) - 1))
        self.list.SetFocus()
        self.select()
