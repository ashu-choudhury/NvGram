"""Reference NVGram plugin: count incoming messages and speak the totals.

This file exists to be read. It is a complete plugin in about a hundred lines,
it uses only the public API, and it exercises every lifecycle hook, one event
hook and two keyboard shortcuts. Copy it, rename the id in ``plugin.json``, and
you have a working add-on.

What it shows, in order:

* ``on_load`` gets a context: your own data directory, settings, log, services.
* ``@hook(NewMessageReceived)`` receives an application event. The manager
  subscribes it when the plugin loads and removes it when the plugin is
  disabled, so nothing keeps firing after that.
* ``@shortcut`` declares a gesture instead of grabbing one. The first gesture is
  the preference, the second is used if another plugin already holds the first.
* ``on_main_frame_ready`` is where the signed-in window first exists, which is
  also the earliest point where ``self.ctx.run_async`` may be used.
* ``on_disable`` and ``on_unload`` are where work is undone and state is saved.
"""

from __future__ import annotations

from typing import Any

from nvgram.api import API_VERSION, NewMessageReceived, Plugin, hook, shortcut

#: How many messages to count before writing the totals to disk.
FLUSH_EVERY = 25


class MessageCounter(Plugin):
    """Counts messages per chat and speaks the running totals."""

    def on_load(self, ctx: Any) -> None:
        super().on_load(ctx)
        self._counts: dict[str, int] = dict(ctx.settings.get("counts", {}))
        self._unsaved = 0
        self._frame_ready = False
        ctx.logger.info(
            "Message Counter %s starting on plugin API %d; %d chat(s) remembered",
            ctx.manifest.version,
            API_VERSION,
            len(self._counts),
        )

    def on_enable(self) -> None:
        self.log.info("Message Counter enabled")

    @hook(NewMessageReceived)
    def on_new_message(self, event: NewMessageReceived) -> None:
        chat_id = str(event.chat_id)
        self._counts[chat_id] = self._counts.get(chat_id, 0) + 1
        self._unsaved += 1
        if self._unsaved >= FLUSH_EVERY:
            self._save()

    @shortcut(
        "Ctrl+Alt+M",
        "Ctrl+Alt+Shift+M",
        id="announce",
        description="Speak how many messages have arrived, and in how many chats",
    )
    def announce(self) -> None:
        total = sum(self._counts.values())
        if total == 0:
            self.ctx.speak("No messages counted yet.")
            return
        self.ctx.speak(
            f"{total} message{'s' if total != 1 else ''} in "
            f"{len(self._counts)} chat{'s' if len(self._counts) != 1 else ''}."
        )

    @shortcut(
        "Ctrl+Alt+R",
        id="reset",
        description="Reset the message counters to zero",
    )
    def reset(self) -> None:
        self._counts.clear()
        self._unsaved = 0
        self._save()
        self.ctx.speak("Message counters reset.")

    def on_main_frame_ready(self, main_frame: Any) -> None:
        self._frame_ready = True
        self.log.info("Main window is ready; counters are live")

    def on_disable(self) -> None:
        self._save()
        self.log.info("Message Counter disabled")

    def on_unload(self) -> None:
        self._save()
        self.log.info("Message Counter unloaded")

    def _save(self) -> None:
        self.ctx.settings.set("counts", self._counts)
        self._unsaved = 0
