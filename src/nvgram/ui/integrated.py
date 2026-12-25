"""Integrated edition commands shared by native menus and keyboard search."""

from datetime import datetime
import time

import wx
import wx.adv

from nvgram.core.events import SpeechAnnounceRequested
from nvgram.services.integrated import (
    draft_stats,
    draft_text,
    message_date,
    next_unread,
    search_rows,
)
from nvgram.services.message_service import retryable
from nvgram.ui.transfers import Transfers
from nvgram.ui.message_formatting import format_message_body
from nvgram.core.user_message import plain


class Picker(wx.Dialog):
    """Keep original indices when filtering duplicate labels."""

    def __init__(self, parent, title, rows, action="Open"):
        super().__init__(parent, title=title, size=(630, 420))
        self.rows = rows
        self.result = None
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(wx.StaticText(self, label="&Filter results"), 0, wx.LEFT | wx.TOP, 10)
        self.query = wx.TextCtrl(self, name="Filter results")
        self.list = wx.ListBox(self, name=title)
        self.ok = wx.Button(self, wx.ID_OK, label=action)
        self.ok.SetDefault()
        root.Add(self.query, 0, wx.EXPAND | wx.ALL, 10)
        root.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        buttons.Add(self.ok, 0, wx.ALL, 8)
        buttons.Add(wx.Button(self, wx.ID_CANCEL), 0, wx.ALL, 8)
        root.Add(buttons, 0, wx.ALIGN_RIGHT)
        self.SetSizer(root)
        self.query.Bind(wx.EVT_TEXT, self.refresh)
        self.query.Bind(wx.EVT_KEY_DOWN, self.key)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.choose)
        self.ok.Bind(wx.EVT_BUTTON, self.choose)
        self.refresh()
        self.query.SetFocus()

    def key(self, event):
        if event.GetKeyCode() == wx.WXK_DOWN and self.indices:
            self.list.SetFocus()
        else:
            event.Skip()

    def refresh(self, event=None):
        self.indices = search_rows(self.rows, self.query.GetValue())
        self.list.Set([self.rows[i] for i in self.indices] or ["No results"])
        self.list.SetSelection(0)
        self.ok.Enable(bool(self.indices))

    def choose(self, event):
        idx = self.list.GetSelection()
        if 0 <= idx < len(self.indices):
            self.result = self.indices[idx]
            self.EndModal(wx.ID_OK)


def choose_caller(parent, client, excluded, title, action):
    contacts = {}
    me = int(client.options.get("my_id") or 0)
    for chat in client.chats.copy().values():
        kind = chat.get("type") or {}
        if kind.get("@type") == "chatTypePrivate":
            contacts[kind["user_id"]] = chat.get("title")
    for uid, user in client.users.copy().items():
        if user.get("is_contact"):
            contacts.setdefault(uid, " ".join(user.get(k, "") for k in ("first_name","last_name")).strip())
        if (user.get("type") or {}).get("@type") in ("userTypeBot","userTypeDeleted","userTypeUnknown"):
            contacts.pop(uid, None)
    rows = sorted((name or "User", uid) for uid, name in contacts.items()
                  if uid and uid != me and uid not in excluded)
    if not rows:
        wx.MessageBox("No other eligible contacts or private chats loaded.", title, parent=parent)
        return None
    with Picker(parent, title, [f"{name} ({uid})" for name, uid in rows], action) as dlg:
        if dlg.ShowModal() == wx.ID_OK and dlg.result is not None:
            return rows[dlg.result][1]
    return None


class Integrated:
    def __init__(self, frame):
        self.frame = frame
        self.panel = frame._conv_panel
        self.client = frame._client
        self.settings = frame._settings_svc
        self.prefs = self.settings.prefs
        self.recent = []
        self.searches = []
        self.retrying = set()
        self.download_window = None
        self.anchor = None
        self.fonts = [
            (w, w.GetFont().GetPointSize())
            for w in (
                frame._chat_list,
                self.panel._msg_list,
                self.panel._input_ctrl,
                frame._search_ctrl,
            )
        ]
        self.zoom()
        self.commands = {}
        bar = frame.GetMenuBar()
        for index, (title, items) in enumerate(
            (
                (
                    "&Navigate",
                    [
                        ("Find a command", "Ctrl+Shift+J", self.palette),
                        ("Toggle favorite chat", "Ctrl+Alt+F", self.favorite),
                        ("Favorite chats", "", lambda: self.inbox("Favorites")),
                        ("Recently opened chats", "Ctrl+Alt+R", lambda: self.inbox("Recent")),
                        ("Drafts", "", lambda: self.inbox("Drafts")),
                        ("Recent searches", "", self.search_history),
                        ("Downloads this session", "Ctrl+Shift+D", self.downloads),
                        ("Connection status", "", lambda: self.report(self.frame.GetStatusBar().GetStatusText(1))),
                        ("Unread mentions", "", lambda: self.inbox("Mentions")),
                        ("Next unread chat", "Ctrl+Alt+U", self.unread),
                        ("Find in loaded messages", "Ctrl+Shift+F", self.find),
                        ("Return from message jump", "Alt+Down", self.back),
                        ("Review last nine messages", "", self.review),
                    ],
                ),
                (
                    "&Message",
                    [
                        ("Message details", "Ctrl+Alt+I", self.details),
                        ("Start or finish range selection", "Ctrl+Alt+X", self.range_select),
                        ("Clear selection", "", self.clear_selection),
                        ("Set message reminder", "", self.remind),
                        ("Manage reminders", "", self.reminders),
                        ("Quick replies", "Ctrl+Alt+Q", self.templates),
                        ("Draft statistics", "Ctrl+Alt+W", self.stats),
                        ("Send options and link previews", "", lambda: self.panel._on_schedule_send(None) if self.can_write() else None),
                        ("Scheduled messages", "", self.queue),
                        ("Retry failed message", "Ctrl+Alt+Y", self.retry),
                        ("Send when online", "", self.online),
                        ("Send animated dice", "", self.dice),
                    ],
                ),
                (
                    "&Preferences",
                    [
                        ("Quiet message notifications", "", self.quiet),
                        ("Hide message previews", "", lambda: self.toggle("private_previews")),
                        ("Use Ctrl+Enter to send", "", lambda: self.toggle("ctrl_enter")),
                        ("Text size", "", self.choose_zoom),
                    ],
                ),
            ),
            1,
        ):
            menu = wx.Menu()
            for name, shortcut, callback in items:
                label = name + ("\t" + shortcut if shortcut else "")
                if name in ("Hide message previews", "Use Ctrl+Enter to send"):
                    item = menu.AppendCheckItem(wx.ID_ANY, label)
                    item.Check(
                        self.prefs.private_previews
                        if name.startswith("Hide")
                        else self.prefs.ctrl_enter
                    )
                else:
                    item = menu.Append(wx.ID_ANY, label)
                self.commands[name] = (item, callback)
                frame.Bind(wx.EVT_MENU, lambda e, fn=callback: self.invoke(fn), item)
            bar.Insert(index, menu, title)
        self.timer = wx.Timer(frame)
        frame.Bind(wx.EVT_TIMER, self.check_reminders, self.timer)
        self.timer.Start(15000)

    def invoke(self, fn):
        try:
            fn()
        except OSError as exc:
            self.report(f"Could not save changes. {plain(exc)}")

    def report(self, text):
        self.frame.SetStatusText(text)
        self.frame._bus.publish_soon(SpeechAnnounceRequested(text, True))

    @property
    def account(self):
        return str(self.client.options.get("my_id") or "")

    @property
    def cid(self):
        return self.panel._chat_id if self.panel.IsShown() else None

    def remember(self, cid):
        self.recent = [cid] + [i for i in self.recent if i != cid][:39]

    def pick(self, title, rows, action="Open"):
        if not rows:
            self.report("No results for " + title)
            return None
        with Picker(self.frame, title, rows, action) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                return dlg.result

    def palette(self):
        names = list(self.commands)[1:]
        actions = [self.commands[name][1] for name in names]
        for name, fn in (
            ("Call history", self.frame._show_history),
            ("Audio filters and diagnostics", self.frame._show_audio),
            ("Starred messages", self.frame._show_stars),
            ("Settings", self.frame._on_open_settings),
            ("Contacts", self.frame._on_open_contacts),
            ("Keyboard shortcuts", self.frame._show_shortcuts),
        ):
            names.append(name)
            actions.append(lambda callback=fn: callback(None))
        idx = self.pick("Find a command", names, "Run")
        if idx is not None:
            actions[idx]()

    def save(self, key, value):
        old = getattr(self.prefs, key)
        setattr(self.prefs, key, value)
        try:
            self.settings.save_prefs()
        except OSError:
            setattr(self.prefs, key, old)
            raise

    def account_save(self, key, rows):
        if not self.account:
            self.report("Account information is still loading.")
            return False
        self.save(key, {**getattr(self.prefs, key), self.account: rows})
        return True

    def queue(self):
        if self.cid:
            self.panel._on_view_scheduled_queue(None)
        else:
            self.report("Open a chat first.")

    def downloads(self):
        if not self.download_window:
            self.download_window = Transfers(self.frame)
        self.download_window.Show()
        self.download_window.Raise()

    def search_history(self):
        if not self.searches:
            return self.report("No searches opened this session.")
        rows = list(self.searches)
        index = self.pick("Recent searches", [*rows, "Clear search history"])
        if index == len(rows):
            self.searches.clear()
            self.report("Search history cleared.")
        elif index is not None:
            if self.cid:
                self.frame._show_chat_list()
            self.frame._search_ctrl.SetValue(rows[index])
            self.frame._search_ctrl.SetFocus()

    def retry(self):
        msg = self.selected()
        if not msg:
            return
        if not retryable(msg):
            return self.report("Retry is unavailable. Check the message error or compose a new message.")
        key = (self.cid,msg["id"])
        if key in self.retrying:
            return self.report("Retry already in progress.")
        if wx.MessageBox("Resend this failed message?", "Retry",wx.YES_NO|wx.NO_DEFAULT,self.frame) != wx.YES:
            return
        self.retrying.add(key)
        future = self.frame._run_async(self.frame._msg_svc.retry_failed(key[0],msg))
        future.add_done_callback(lambda f:wx.CallAfter(self.retry_done,key,f))

    def retry_done(self,key,future):
        self.retrying.discard(key)
        if not self.frame:
            return
        try:
            message = future.result()
        except Exception as exc:
            return self.report(f"Retry failed. {plain(exc)}")
        if key[0] == self.cid:
            self.panel.replace_outgoing(key[1],message)
        self.report("Retry submitted.")

    def favorite(self):
        focus = wx.Window.FindFocus()
        in_chats = focus is not None and self.frame._chats_panel.IsDescendant(focus)
        cid = self.frame._selected_chat_id() if in_chats else self.cid
        if not self.panel.IsShown() and not in_chats:
            cid = self.frame._selected_chat_id()
        if not cid:
            return self.report("Select a chat first.")
        ids = self.prefs.favorites.get(self.account, [])
        updated = [i for i in ids if i != cid] if cid in ids else [cid, *ids]
        if self.account_save("favorites", updated):
            self.report("Favorite removed." if cid in ids else "Chat added to favorites.")

    def inbox(self, kind):
        chats = self.client.chats.copy()
        if kind == "Favorites":
            ids = self.prefs.favorites.get(self.account, [])
        elif kind == "Recent":
            ids = self.recent
        elif kind == "Drafts":
            ids = [cid for cid, chat in chats.items() if draft_text(chat.get("draft_message"))]
        else:
            ids = [cid for cid, chat in chats.items() if chat.get("unread_mention_count")]
        ids = [cid for cid in ids if cid in chats]
        labels = []
        for cid in ids:
            chat = chats[cid]
            label = chat.get("title") or str(cid)
            if kind == "Mentions":
                label += f" — {chat['unread_mention_count']} mentions"
            if kind == "Drafts" and not self.prefs.private_previews:
                label += " — " + draft_text(chat.get("draft_message"))[:80]
            labels.append(label)
        idx = self.pick(kind, labels)
        if idx is not None:
            self.frame.open_chat_by_id(ids[idx])

    def unread(self):
        target = next_unread(self.client.get_unread_chats(), self.cid)
        if target:
            self.frame.open_chat_by_id(target)
        else:
            self.report("No other unread chats in the main list.")

    def selected(self):
        msg = self.panel._msg_list.get_selected_message() if self.cid else None
        if not msg:
            self.report("Select a message first.")
        return msg

    def messages(self):
        return (
            [m for m in self.panel._msg_list._model.messages if m.get("id", 0) > 0]
            if self.cid
            else []
        )

    def find(self):
        cid = self.cid
        messages = self.messages()[::-1]
        labels = [
            f"{message_date(m)} — {self.panel._get_sender_name(m)} — "
            f"{m['content']['@type'].removeprefix('message')} — {format_message_body(m)}"
            for m in messages
        ]
        idx = self.pick("Filter by date, sender, type or text", labels)
        if idx is not None and cid == self.cid:
            self.panel._jump_to_message_id(messages[idx]["id"])

    def back(self):
        if not self.cid or not self.panel.jump_history:
            return self.report("No previous message position.")
        self.panel._jump_to_message_id(self.panel.jump_history.pop(), remember=False)

    def review(self, number=None):
        messages = self.messages()[-9:][::-1]
        if number is None:
            idx = self.pick(
                "Newest first. Alt+1 through Alt+9 also read these messages",
                [self.panel._format_message(m) for m in messages],
                "Read",
            )
            if idx is None:
                return
        else:
            idx = number - 1
        self.report(
            self.panel._format_message(messages[idx])
            if idx < len(messages)
            else "Message unavailable."
        )

    def details(self):
        msg = self.selected()
        if msg:
            rows = [
                f"Message: {self.panel._format_message(msg)}",
                f"Sent: {message_date(msg)}",
                f"Message ID: {msg['id']}",
            ]
            if msg.get("edit_date"):
                rows.append(f"Edited: {message_date({'date': msg['edit_date']})}")
            info = msg.get("interaction_info") or {}
            rows.append(f"Views: {info.get('view_count', 0)}")
            rows.append(f"Forwards: {info.get('forward_count', 0)}")
            with wx.Dialog(self.frame, title="Message details", size=(520, 360)) as dlg:
                box = wx.BoxSizer(wx.VERTICAL)
                lst = wx.ListBox(dlg, choices=rows, name="Message details")
                if rows:
                    lst.SetSelection(0)

                def _copy_row(_e=None):
                    sel = lst.GetSelection()
                    if 0 <= sel < len(rows) and wx.TheClipboard.Open():
                        try:
                            wx.TheClipboard.SetData(wx.TextDataObject(rows[sel]))
                        finally:
                            wx.TheClipboard.Close()

                def _on_key(ev):
                    code = ev.GetKeyCode()
                    if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) or (ev.ControlDown() and code == ord("C")):
                        _copy_row()
                        return
                    ev.Skip()

                lst.Bind(wx.EVT_KEY_DOWN, _on_key)
                lst.Bind(wx.EVT_LISTBOX_DCLICK, _copy_row)
                box.Add(lst, 1, wx.ALL | wx.EXPAND, 10)
                btns = wx.BoxSizer(wx.HORIZONTAL)
                copy_btn = wx.Button(dlg, label="&Copy Selected")
                copy_btn.Bind(wx.EVT_BUTTON, _copy_row)
                btns.Add(copy_btn, 0, wx.RIGHT, 8)
                btns.Add(wx.Button(dlg, wx.ID_CANCEL, "&Close"), 0)
                box.Add(btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.ALIGN_RIGHT, 10)
                dlg.SetSizer(box)
                lst.SetFocus()
                dlg.ShowModal()

    def range_select(self):
        msg = self.selected()
        if not msg:
            return
        ids = [m["id"] for m in self.messages()]
        if msg["id"] not in ids:
            return self.report("Select a sent message.")
        if not self.anchor or self.anchor[0] != self.cid or self.anchor[1] not in ids:
            self.anchor = (self.cid, msg["id"])
            return self.report("Start marked. Move to the last message and repeat.")
        start, end = sorted((ids.index(self.anchor[1]), ids.index(msg["id"])))
        self.panel._selected_ids.update(ids[start : end + 1])
        self.anchor = None
        self.refresh_selection()

    def clear_selection(self):
        self.anchor = None
        self.panel._selected_ids.clear()
        self.refresh_selection()

    def refresh_selection(self):
        model = self.panel._msg_list._model
        model._text_cache.clear()
        for idx in range(len(model.messages)):
            model.RowChanged(idx)
        self.report(f"{len(self.panel._selected_ids)} messages selected.")

    def can_write(self):
        if self.cid and self.panel._input_ctrl.IsEnabled() and self.panel._input_ctrl.IsShown():
            return True
        self.report("Open a writable chat first.")
        return False

    def templates(self):
        if not self.can_write():
            return
        rows = self.prefs.templates.get(self.account, [])
        idx = self.pick(
            "Quick replies", ["Create a local reply", "Delete a reply", *rows], "Choose"
        )
        if idx == 0:
            text = wx.GetTextFromUser(
                "Reply text stored on this device", "New quick reply", "", self.frame
            )
            if text.strip() and self.account_save("templates", [text, *rows]):
                self.report("Quick reply saved.")
        elif idx == 1:
            remove = self.pick("Delete a quick reply", rows, "Delete")
            if remove is not None and self.account_save(
                "templates", rows[:remove] + rows[remove + 1 :]
            ):
                self.report("Reply deleted.")
        elif idx is not None:
            self.panel._input_ctrl.WriteText(rows[idx - 2])
            self.panel._input_ctrl.SetFocus()

    def stats(self):
        if self.can_write():
            self.report(draft_stats(self.panel._input_ctrl.GetValue()))

    def online(self):
        if not self.can_write():
            return
        chat = self.client.chats.get(self.cid) or {}
        kind = chat.get("type", {})
        uid = kind.get("user_id")
        if (
            kind.get("@type") != "chatTypePrivate"
            or not uid
            or str(uid) == self.account
            or self.client.users.get(uid, {}).get("type", {}).get("@type") == "userTypeBot"
        ):
            return self.report("Online delivery needs a private contact.")
        if not self.panel._input_ctrl.GetValue().strip():
            return self.report("Write a message first.")
        if (
            wx.MessageBox(
                "Send this draft when the contact is next online?",
                "Schedule message",
                wx.YES_NO | wx.NO_DEFAULT,
                self.frame,
            )
            == wx.YES
        ):
            self.panel._on_send(None, when_online=True)

    def dice(self):
        if not self.can_write():
            return
        games = ["🎲 Dice", "🎯 Darts", "🏀 Basketball", "⚽ Football", "🎳 Bowling", "🎰 Slots"]
        idx = self.pick("Send an animated roll", games, "Send")
        if idx is not None:
            future = self.frame._run_async(
                self.frame._msg_svc.send_dice(
                    self.cid, games[idx].split()[0], self.panel._message_thread_id
                )
            )
            future.add_done_callback(lambda f: wx.CallAfter(self.dice_result, f))

    def dice_result(self, future):
        if self.frame:
            self.report("Roll failed." if future.exception() else "Roll sent.")

    def remind(self):
        msg = self.selected()
        if not msg:
            return
        if (
            msg["id"] <= 0
            or msg.get("self_destruct_type")
            or ((self.client.chats.get(self.cid) or {}).get("type") or {}).get("@type") == "chatTypeSecret"
        ):
            return self.report("This message cannot have a reminder.")
        minutes = wx.GetNumberFromUser(
            "Local reminder", "Minutes from now", "Remind me", 15, 1, 525600, self.frame
        )
        if minutes > 0:
            rows = self.prefs.reminders.get(self.account, [])
            if self.account_save(
                "reminders", sorted([*rows, (int(time.time()) + minutes * 60, self.cid, msg["id"])])
            ):
                self.report("Reminder scheduled on this device.")

    def reminders(self):
        rows = self.prefs.reminders.get(self.account, [])
        labels = [
            f"{datetime.fromtimestamp(abs(d)):%Y-%m-%d %H:%M} — "
            f"{self.client.chats.get(c, {}).get('title', c)} — Message {m}"
            for d, c, m in rows
        ]
        idx = self.pick("Message reminders", labels, "Choose")
        if idx is None:
            return
        choice = self.pick("Reminder action", ["Open message", "Remove reminder"])
        if choice == 0:
            _, cid, mid = rows[idx]
            self.frame.open_chat_by_id(cid, message_id=mid)
        elif choice == 1:
            self.account_save("reminders", rows[:idx] + rows[idx + 1 :])

    def check_reminders(self, event):
        rows = self.prefs.reminders.get(self.account, [])
        now = time.time()
        if now < self.prefs.quiet_until:
            return
        due = [row for row in rows if 0 < row[0] <= now]
        if not due:
            return
        # Negative timestamps mark delivered reminders until explicitly removed.
        updated = [(-d if 0 < d <= now else d, c, m) for d, c, m in rows]
        try:
            self.account_save("reminders", updated)
        except OSError:
            return self.report("Could not update reminders.")
        text = f"{len(due)} message reminders due. Open Manage reminders."
        self.report(text)
        wx.adv.NotificationMessage("NVGram", text, parent=self.frame).Show()

    def quiet(self):
        choices = [0, 15, 60, 240, 480]
        idx = self.pick(
            "Quiet message notifications",
            ["Resume now", "15 minutes", "1 hour", "4 hours", "8 hours"],
        )
        if idx is not None:
            self.save("quiet_until", int(time.time()) + choices[idx] * 60 if idx else 0)
            self.report(
                "Message notifications paused for " + str(choices[idx]) + " minutes."
                if idx
                else "Notifications resumed."
            )

    def toggle(self, key):
        name = "Hide message previews" if key == "private_previews" else "Use Ctrl+Enter to send"
        try:
            self.save(key, not getattr(self.prefs, key))
        finally:
            self.commands[name][0].Check(getattr(self.prefs, key))
        if key == "private_previews":
            self.frame._refresh_chats()
        self.report(name + (" enabled." if getattr(self.prefs, key) else " disabled."))

    def choose_zoom(self):
        sizes = [0, 2, 4, 6, 8]
        idx = self.pick(
            "Chat and message text size", ["System size", *[f"Add {i} points" for i in sizes[1:]]]
        )
        if idx is not None:
            self.save("zoom", sizes[idx])
            self.zoom()

    def zoom(self):
        for control, base in self.fonts:
            font = control.GetFont()
            font.SetPointSize(base + max(0, min(8, self.prefs.zoom)))
            control.SetFont(font)
            if hasattr(control, "SetRowHeight"):
                control.SetRowHeight(control.GetCharHeight() + 12)
        self.frame.Layout()
