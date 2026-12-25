"""Accessible Bot Inline Keyboard dialog."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import wx

from nvgram.core.event_bus import EventBus
from nvgram.core.events import OpenUrlRequested, SpeechAnnounceRequested
from nvgram.services.link_service import is_telegram_url
from nvgram.services.message_service import MessageService
from nvgram.core.user_message import plain


class BotKeyboardDialog(wx.Dialog):
    """Presents a message's replyMarkupInlineKeyboard as an accessible list."""

    def __init__(
        self,
        parent: wx.Window,
        chat_id: int,
        message: dict[str, Any],
        bus: EventBus,
        msg_svc: MessageService,
        run_async: Callable[[Any], None],
        on_switch_inline: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent, title="Bot Buttons", size=(440, 320))
        self._chat_id = chat_id
        self._message_id = int(message.get("id", 0))
        self._bus = bus
        self._msg_svc = msg_svc
        self._run_async = run_async
        self._on_switch_inline = on_switch_inline
        self._buttons: list[dict[str, Any]] = []

        markup = message.get("reply_markup", {})
        for row in markup.get("rows", ()):
            for btn in row:
                self._buttons.append(btn)

        root = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListBox(self)
        self._list.SetName("Bot Inline Buttons")
        for btn in self._buttons:
            text = btn.get("text", "Button")
            btype = btn.get("type", {}).get("@type", "")
            if btype == "inlineKeyboardButtonTypeUrl":
                label = f"{text} (Link: {btn['type'].get('url', '')})"
            elif btype == "inlineKeyboardButtonTypeSwitchInline":
                label = f"{text} (Inline query)"
            elif btype == "inlineKeyboardButtonTypeCopyText":
                label = f"{text} (Copy text)"
            else:
                label = text
            self._list.Append(label)

        if self._buttons:
            self._list.SetSelection(0)
        root.Add(self._list, 1, wx.ALL | wx.EXPAND, 10)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        act_btn = wx.Button(self, label="Activate")
        act_btn.SetDefault()
        close_btn = wx.Button(self, wx.ID_CLOSE, "&Close")
        self.SetEscapeId(wx.ID_CLOSE)
        btn_row.Add(act_btn, 0, wx.RIGHT, 8)
        btn_row.AddStretchSpacer()
        btn_row.Add(close_btn, 0)
        root.Add(btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(root)

        self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self._activate_selected())
        act_btn.Bind(wx.EVT_BUTTON, lambda _e: self._activate_selected())
        close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
        self._list.SetFocus()

    def _activate_selected(self) -> None:
        idx = self._list.GetSelection()
        if not (0 <= idx < len(self._buttons)):
            return
        btn = self._buttons[idx]
        btype = btn.get("type", {})
        tname = btype.get("@type", "")
        if tname == "inlineKeyboardButtonTypeCallback":
            data_b64 = str(btype.get("data", ""))
            self._run_async(self._send_callback(data_b64))
            self.Close()
        elif tname == "inlineKeyboardButtonTypeUrl":
            url = str(btype.get("url", "")).strip()
            if url:
                try:
                    parts = urlsplit(url)
                    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url) or parts.username is not None:
                        raise ValueError("Unsafe URL")
                    if is_telegram_url(url):
                        self._bus.publish_soon(OpenUrlRequested(url))
                    elif parts.scheme in ("http", "https") and parts.hostname:
                        wx.LaunchDefaultBrowser(url)
                    elif parts.scheme == "mailto" and parts.path:
                        wx.LaunchDefaultApplication(url)
                    else:
                        raise ValueError("Unsupported scheme")
                except (ValueError, OSError, RuntimeError):
                    self._bus.publish_soon(
                        SpeechAnnounceRequested("Blocked unsafe or unsupported link.", True)
                    )
            self.Close()
        elif tname == "inlineKeyboardButtonTypeSwitchInline":
            query = str(btype.get("query", ""))
            if self._on_switch_inline is not None:
                self._on_switch_inline(query)
            self.Close()
        elif tname == "inlineKeyboardButtonTypeCopyText":
            copy_txt = str(btype.get("text", ""))
            if copy_txt and wx.TheClipboard.Open():
                try:
                    wx.TheClipboard.SetData(wx.TextDataObject(copy_txt))
                finally:
                    wx.TheClipboard.Close()
                self._run_async(self._bus.publish(SpeechAnnounceRequested("Copied", False)))
            self.Close()
        else:
            self._run_async(
                self._bus.publish(
                    SpeechAnnounceRequested(f"Unsupported button type: {tname}", True)
                )
            )

    async def _send_callback(self, data_b64: str) -> None:
        try:
            res = await self._msg_svc.click_inline_button(
                self._chat_id, self._message_id, data_b64
            )
            text = str(res.get("text", "")).strip()
            url = str(res.get("url", "")).strip()
            if res.get("show_alert") and text:
                wx.CallAfter(
                    lambda: wx.MessageBox(text, "Bot Alert", wx.OK, self if self else None)
                )
            elif text:
                await self._bus.publish(SpeechAnnounceRequested(text, True))
            if url:
                if is_telegram_url(url):
                    self._bus.publish_soon(OpenUrlRequested(url))
        except Exception as err:
            await self._bus.publish(SpeechAnnounceRequested(f"Bot error. {plain(err)}", True))
