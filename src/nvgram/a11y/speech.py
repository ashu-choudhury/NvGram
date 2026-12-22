"""Cross-platform screen reader announcement service.

On Linux: sends messages directly to the active screen reader (Orca / Linda)
via the `org.gnome.Orca.Service` D-Bus interface (`PresentMessage`), never
invoking `espeak-ng` or `speech-dispatcher` directly.
On Windows/macOS: uses `accessible_output3` to speak via NVDA/JAWS/VoiceOver.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from nvgram.core.event_bus import EventBus
from nvgram.core.events import SpeechAnnounceRequested

logger = logging.getLogger(__name__)


class SpeechService:
    """Listens for SpeechAnnounceRequested events and forwards them to the screen reader."""

    def __init__(self, bus: EventBus, *, enabled: bool = True) -> None:
        self._bus = bus
        self.enabled = enabled
        self._is_linux = sys.platform.startswith("linux")
        self._orca_proxy: Any = None
        self._ao3_speaker: Any = None

        if self._is_linux:
            self._init_linux_screen_reader()
        else:
            try:
                from accessible_output3.outputs.auto import Auto

                self._ao3_speaker = Auto()
            except Exception:
                self._ao3_speaker = None

        self._unsub = self._bus.subscribe(SpeechAnnounceRequested, self._on_speech, weak=False)

    def _init_linux_screen_reader(self) -> Any:
        """Build the Orca/Linda proxy, or return None when the session bus is not there."""
        try:
            from gi.repository import Gio

            proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES | Gio.DBusProxyFlags.DO_NOT_AUTO_START,
                None,
                "org.gnome.Orca.Service",
                "/org/gnome/Orca/Service",
                "org.gnome.Orca.Service",
                None,
            )
            # The proxy keeps tracking the name, so a reader that restarts is picked up.
            self._orca_proxy = proxy
            return proxy
        except Exception:
            logger.warning(
                "org.gnome.Orca.Service is not reachable on the session bus; "
                "announcements will be dropped until it is",
                exc_info=True,
            )
            return None

    def _screen_reader_proxy(self) -> Any:
        """Return the reader proxy, creating it now if it was missing at startup.

        The proxy used to be built once in __init__. If the session bus was not up
        yet, or the reader started after NVGram, every announcement for the rest of
        the session was dropped silently with no second attempt.
        """
        if self._orca_proxy is None:
            return self._init_linux_screen_reader()
        return self._orca_proxy

    def close(self) -> None:
        self._unsub()
        self._orca_proxy = None

    async def _on_speech(self, event: SpeechAnnounceRequested) -> None:
        if not self.enabled or not event.text.strip():
            return
        await self.speak(event.text, interrupt=event.interrupt)

    async def speak(self, text: str, *, interrupt: bool = False) -> None:
        """Send an announcement directly to the user's screen reader."""
        if self._is_linux:
            try:
                await asyncio.to_thread(self._present_message_dbus, text)
            except Exception:
                logger.debug("PresentMessage D-Bus call failed", exc_info=True)
            return

        if self._ao3_speaker is not None:
            try:
                await asyncio.to_thread(self._ao3_speaker.speak, text, interrupt)
            except Exception:
                logger.debug("accessible-output3 speak failed", exc_info=True)

    def _present_message_dbus(self, text: str) -> None:
        proxy = self._screen_reader_proxy()
        if proxy is None:
            return
        try:
            from gi.repository import GLib
        except Exception:
            logger.debug("PyGObject is unavailable, so the screen reader cannot be reached", exc_info=True)
            return

        proxy.call_sync(
            "PresentMessage",
            GLib.Variant("(s)", (text,)),
            0,
            500,
            None,
        )
