"""Accessible Create Poll / Quiz and View / Vote Poll dialogs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from nvgram.services.message_service import MessageService
from nvgram.core.user_message import plain


class CreatePollDialog(wx.Dialog):
    """Accessible dialog to create a regular poll or quiz."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
    ) -> None:
        super().__init__(parent, title="Create Poll", size=(460, 440))
        self._chat_id = chat_id
        self._msg_svc = msg_svc
        self._run_async = run_async

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(wx.StaticText(self, label="&Question:"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        self._question = wx.TextCtrl(self)
        self._question.SetName("Poll Question")
        root.Add(self._question, 0, wx.ALL | wx.EXPAND, 10)

        root.Add(
            wx.StaticText(self, label="&Options (one per line, 2 to 10):"),
            0,
            wx.LEFT | wx.RIGHT,
            10,
        )
        self._options = wx.TextCtrl(self, style=wx.TE_MULTILINE, size=(-1, 120))
        self._options.SetName("Poll Options")
        root.Add(self._options, 1, wx.ALL | wx.EXPAND, 10)

        self._anon_cb = wx.CheckBox(self, label="&Anonymous voting")
        self._anon_cb.SetValue(True)
        self._multi_cb = wx.CheckBox(self, label="Allow &multiple answers")
        self._quiz_cb = wx.CheckBox(self, label="Qui&z mode (1-based correct option below)")
        root.Add(self._anon_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        root.Add(self._multi_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        root.Add(self._quiz_cb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        qrow = wx.BoxSizer(wx.HORIZONTAL)
        qrow.Add(wx.StaticText(self, label="Correct option #:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._correct_spin = wx.SpinCtrl(self, min=1, max=10, initial=1)
        qrow.Add(self._correct_spin, 0)
        root.Add(qrow, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        btns = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btns:
            root.Add(btns, 0, wx.ALL | wx.EXPAND, 8)
        self.SetSizer(root)

        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        self._question.SetFocus()

    def _on_ok(self, _event: wx.CommandEvent) -> None:
        q = self._question.GetValue().strip()
        opts = [line.strip() for line in self._options.GetValue().splitlines() if line.strip()]
        if not q or len(opts) < 2:
            wx.MessageBox("Please enter a question and at least 2 options.", "Poll", wx.OK, self)
            return
        correct_id: int | None = None
        if self._quiz_cb.GetValue():
            idx = self._correct_spin.GetValue() - 1
            if 0 <= idx < len(opts):
                correct_id = idx
        future = self._run_async(
            self._msg_svc.send_poll(
                self._chat_id,
                q,
                opts[:10],
                is_anonymous=self._anon_cb.GetValue(),
                allows_multiple_answers=self._multi_cb.GetValue() and correct_id is None,
                correct_option_id=correct_id,
            )
        )
        if future is not None:
            future.add_done_callback(lambda f: wx.CallAfter(self._on_send_done, f))
        self.EndModal(wx.ID_OK)

    def _on_send_done(self, future: Any) -> None:
        if future.cancelled():
            return
        if exc := future.exception():
            wx.MessageBox(f"Could not create poll. {plain(exc)}", "Poll", wx.OK | wx.ICON_ERROR, self.GetParent())


class ViewPollDialog(wx.Dialog):
    """Accessible dialog to view poll results and vote/retract/close."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        message: dict[str, Any],
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
    ) -> None:
        poll = message.get("content", {}).get("poll", {})
        question = poll.get("question", {}).get("text", "Poll")
        super().__init__(parent, title=f"Poll — {question}", size=(480, 380))
        self._chat_id = chat_id
        self._message_id = int(message.get("id", 0))
        self._poll = poll
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._options: list[dict[str, Any]] = list(poll.get("options", ()))

        root = wx.BoxSizer(wx.VERTICAL)
        total = int(poll.get("total_voter_count", 0))
        status = "Closed" if poll.get("is_closed") else "Open"
        root.Add(
            wx.StaticText(self, label=f"{question} ({total} votes, {status})"),
            0,
            wx.ALL | wx.EXPAND,
            10,
        )

        self._list = wx.CheckListBox(self)
        self._list.SetName("Poll Options")
        for idx, opt in enumerate(self._options):
            txt = opt.get("text", {}).get("text", f"Option {idx + 1}")
            cnt = int(opt.get("voter_count", 0))
            pct = int(opt.get("vote_percentage", 0))
            chosen = " [Your Vote]" if opt.get("is_chosen") else ""
            self._list.Append(f"{txt} — {cnt} votes ({pct}%){chosen}")
            if opt.get("is_chosen"):
                self._list.Check(idx, True)
        root.Add(self._list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)

        row = wx.BoxSizer(wx.HORIZONTAL)
        vote_btn = wx.Button(self, label="Submit Vote")
        retract_btn = wx.Button(self, label="Retract Vote")
        stop_btn = wx.Button(self, label="Close Poll")
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")

        is_closed = bool(poll.get("is_closed", False))
        vote_btn.Enable(not is_closed)
        retract_btn.Enable(not is_closed)
        stop_btn.Enable(not is_closed and bool(message.get("can_be_edited", False)))

        row.Add(vote_btn, 0, wx.RIGHT, 6)
        row.Add(retract_btn, 0, wx.RIGHT, 6)
        row.Add(stop_btn, 0, wx.RIGHT, 6)
        row.AddStretchSpacer()
        row.Add(close_btn, 0)
        root.Add(row, 0, wx.ALL | wx.EXPAND, 10)
        self.SetSizer(root)

        vote_btn.Bind(wx.EVT_BUTTON, self._on_vote)
        retract_btn.Bind(wx.EVT_BUTTON, self._on_retract)
        stop_btn.Bind(wx.EVT_BUTTON, self._on_stop)
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self._list.SetFocus()

    def _on_vote(self, _event: wx.CommandEvent) -> None:
        chosen = [i for i in range(self._list.GetCount()) if self._list.IsChecked(i)]
        if not chosen:
            return
        self._run_async(self._msg_svc.set_poll_answer(self._chat_id, self._message_id, chosen))
        self.Close()

    def _on_retract(self, _event: wx.CommandEvent) -> None:
        self._run_async(self._msg_svc.set_poll_answer(self._chat_id, self._message_id, []))
        self.Close()

    def _on_stop(self, _event: wx.CommandEvent) -> None:
        self._run_async(self._msg_svc.stop_poll(self._chat_id, self._message_id))
        self.Close()
