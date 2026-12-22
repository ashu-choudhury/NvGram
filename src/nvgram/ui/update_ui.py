"""User-controlled update checks and background staging."""

import asyncio

import wx

from nvgram import APP_TITLE
from nvgram.services import updater
from nvgram.core.user_message import plain


class UpdateUI:
    def __init__(self, frame, menu):
        self.frame = frame
        if updater.is_flatpak():
            self.check_item = None
            self.auto = None
            return
        self.check_item = menu.Append(wx.ID_ANY, "Check for &updates…")
        self.auto = menu.AppendCheckItem(wx.ID_ANY, "Check GitHub for updates at startup")
        self.auto.Check(frame._settings_svc.prefs.check_updates)
        frame.Bind(wx.EVT_MENU, lambda event: self.start(False), self.check_item)
        frame.Bind(wx.EVT_MENU, self.toggle, self.auto)
        if self.auto.IsChecked():
            wx.CallAfter(self.start, True)

    def toggle(self, event):
        settings = self.frame._settings_svc
        settings.prefs.check_updates = self.auto.IsChecked()
        try:
            settings.save_prefs()
        except OSError:
            self.auto.Check(not self.auto.IsChecked())
            settings.prefs.check_updates = self.auto.IsChecked()
            wx.MessageBox("Could not save update preference.", APP_TITLE, parent=self.frame)

    def start(self, automatic):
        if not self.frame or not self.check_item.IsEnabled():
            return
        self.automatic = automatic
        self.work("Checking for updates…", updater.check, self.checked)

    def work(self, label, operation, callback, *args):
        self.frame.SetStatusText(label)
        self.check_item.Enable(False)
        future = self.frame._run_async(asyncio.to_thread(operation, *args))
        future.add_done_callback(lambda f: wx.CallAfter(self.complete, f, callback))

    def complete(self, future, callback):
        if not self.frame or self.frame.IsBeingDeleted():
            return
        self.check_item.Enable()
        try:
            result = future.result()
        except Exception as exc:
            text = f"Update failed. {plain(exc)}"
            self.frame.SetStatusText(text)
            if not self.automatic:
                wx.MessageBox(text, APP_TITLE, wx.OK | wx.ICON_ERROR, self.frame)
            return
        self.frame.SetStatusText("")
        callback(result)

    def checked(self, release):
        if not release:
            if not self.automatic:
                wx.MessageBox("No newer Integrated release found.", APP_TITLE, parent=self.frame)
            return
        self.automatic = False
        root = updater.update_directory()
        if root is None:
            if (
                wx.MessageBox(
                    f"Integrated {release.version} is available. Open GitHub Releases?",
                    APP_TITLE,
                    wx.YES_NO | wx.NO_DEFAULT,
                    self.frame,
                )
                == wx.YES
            ):
                wx.LaunchDefaultBrowser(updater.PAGE)
            return
        text = f"Install Integrated {release.version} from GitHub for the next launch?\n\n{release.notes}"
        if wx.MessageBox(text, APP_TITLE, wx.YES_NO | wx.NO_DEFAULT, self.frame) == wx.YES:
            self.work(
                "Downloading and checking update…", updater.stage, self.installed, release, root
            )

    def installed(self, result):
        wx.MessageBox(
            "Update ready. Close NVGram and start it again with run-linux.",
            APP_TITLE,
            parent=self.frame,
        )
