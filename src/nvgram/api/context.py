"""The typed context handed to every plugin, and per-plugin storage.

The context is a convenience handle onto the live application, not a cage: a
plugin may import anything it likes. What it does buy is namespacing, so two
plugins cannot collide by accident: every plugin gets its own data directory,
its own settings file, its own log file, and its own prefix for earcon ids and
hook names.
"""

from __future__ import annotations

import json
import logging
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nvgram.api.errors import PluginAPIError
from nvgram.api.manifest import PluginManifest
from nvgram.core.events import DomainEvent, SpeechAnnounceRequested

if TYPE_CHECKING:  # pragma: no cover - typing only, never imported at runtime
    from nvgram.a11y.speech import SpeechService
    from nvgram.core.event_bus import EventBus
    from nvgram.media.audio_service import AudioService
    from nvgram.media.call_service import CallService
    from nvgram.services.auth_service import AuthService
    from nvgram.services.chat_service import ChatService
    from nvgram.services.client_service import ClientService
    from nvgram.services.link_service import LinkService
    from nvgram.services.message_service import MessageService
    from nvgram.services.secret_chat_service import SecretChatService
    from nvgram.services.settings_service import SettingsService


class PluginSettings:
    """A small JSON key/value store owned by one plugin.

    Lives at ``<plugin data dir>/settings.json`` and is written atomically, so a
    crash mid-write cannot leave a half file. There is no shared settings space,
    which is what makes collisions between plugins impossible.
    """

    def __init__(self, path: Path, plugin_id: str) -> None:
        self.path = Path(path)
        self.plugin_id = plugin_id
        self._values: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            logging.getLogger(f"nvgram.plugins.{self.plugin_id}").warning(
                "Could not read %s; starting with empty settings", self.path, exc_info=True
            )
            return {}
        values = raw.get("values", {}) if isinstance(raw, dict) else {}
        return values if isinstance(values, dict) else {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"plugin_id": self.plugin_id, "version": 1, "values": self._values},
            indent=2,
            sort_keys=True,
        )
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, delete=False
        ) as tmp:
            tmp_path = Path(tmp.name)
            try:
                tmp.write(payload)
                tmp.flush()
                tmp.close()
                tmp_path.replace(self.path)
            finally:
                tmp_path.unlink(missing_ok=True)

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._values[key] = value
        self._save()

    def update(self, values: Mapping[str, Any]) -> None:
        self._values.update(values)
        self._save()

    def delete(self, key: str) -> bool:
        if key not in self._values:
            return False
        del self._values[key]
        self._save()
        return True

    def all(self) -> dict[str, Any]:
        return dict(self._values)

    def clear(self) -> None:
        self._values.clear()
        self._save()


@dataclass(slots=True)
class PluginContext:
    """Everything a plugin is given at load time."""

    manifest: PluginManifest
    plugin_dir: Path
    data_dir: Path
    lib_dir: Path
    native_dir: Path
    logger: logging.Logger
    app: Any = None
    main_frame: Any = None
    _settings: PluginSettings | None = None
    _subscriptions: list[Callable[[], None]] = field(default_factory=list)
    _closed: bool = False

    # --- identity and storage ---

    @property
    def plugin_id(self) -> str:
        return self.manifest.id

    @property
    def log_path(self) -> Path:
        """This plugin's own log file, inside its data directory."""
        return self.data_dir / "plugin.log"

    @property
    def settings(self) -> PluginSettings:
        """Namespaced settings for this plugin, persisted as JSON."""
        if self._settings is None:
            self._settings = PluginSettings(self.data_dir / "settings.json", self.plugin_id)
        return self._settings

    def namespaced(self, key: str) -> str:
        """Prefix a key with this plugin's id, for anything shared later."""
        return f"{self.plugin_id}.{key}"

    def earcon(self, name: str) -> str:
        """Return a namespaced earcon id, for example ``my_plugin.ping``."""
        return f"{self.plugin_id}.{name}"

    # --- live application objects ---

    @property
    def bus(self) -> "EventBus | None":
        return getattr(self.app, "bus", None)

    @property
    def client(self) -> "ClientService | None":
        return getattr(self.app, "client_svc", None)

    @property
    def auth_svc(self) -> "AuthService | None":
        return getattr(self.app, "auth_svc", None)

    @property
    def chat_svc(self) -> "ChatService | None":
        return getattr(self.app, "chat_svc", None)

    @property
    def msg_svc(self) -> "MessageService | None":
        return getattr(self.app, "msg_svc", None)

    @property
    def secret_svc(self) -> "SecretChatService | None":
        return getattr(self.app, "secret_svc", None)

    @property
    def settings_svc(self) -> "SettingsService | None":
        return getattr(self.app, "settings_svc", None)

    @property
    def call_svc(self) -> "CallService | None":
        return getattr(self.app, "call_svc", None)

    @property
    def audio_svc(self) -> "AudioService | None":
        return getattr(self.app, "audio_svc", None)

    @property
    def link_svc(self) -> "LinkService | None":
        return getattr(self.app, "link_svc", None)

    @property
    def speech_svc(self) -> "SpeechService | None":
        return getattr(self.app, "speech_svc", None)

    @property
    def run_async(self) -> Callable[[Any], Any]:
        """Run a coroutine on the application's asyncio loop.

        Raises instead of blocking when the loop is not running yet, which is the
        case during ``on_load``. Use it from ``on_main_frame_ready`` or later, or
        from a hook.
        """
        app = self.app
        if app is None or not hasattr(app, "run_async"):
            raise PluginAPIError(f"{self.plugin_id}: no asyncio loop is available")

        def _run(coro: Any) -> Any:
            ready = getattr(app, "_loop_ready", None)
            if ready is not None and hasattr(ready, "is_set") and not ready.is_set():
                raise PluginAPIError(
                    f"{self.plugin_id}: run_async() is not available during on_load(); "
                    "the asyncio loop starts after plugins load. Call it from "
                    "on_main_frame_ready() or from an event hook."
                )
            return app.run_async(coro)

        return _run

    # --- events ---

    def on(self, event_type: type[DomainEvent], handler: Callable[[Any], Any],
           *, weak: bool = True) -> Callable[[], None]:
        """Subscribe a handler to an event, cleaned up automatically on unload."""
        self._ensure_open()
        bus = self.bus
        if bus is None:
            raise PluginAPIError(f"{self.plugin_id}: no EventBus is available")
        unsubscribe = bus.subscribe(event_type, handler, weak=weak)
        self._subscriptions.append(unsubscribe)
        return unsubscribe

    def emit(self, event: DomainEvent) -> None:
        """Publish an event to the application without waiting for it."""
        self._ensure_open()
        bus = self.bus
        if bus is None:
            raise PluginAPIError(f"{self.plugin_id}: no EventBus is available")
        bus.publish_soon(event)

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        """Ask the screen reader to announce text, through the app's speech service."""
        self.emit(SpeechAnnounceRequested(text=text, interrupt=interrupt))

    # --- teardown ---

    def _ensure_open(self) -> None:
        if self._closed:
            raise PluginAPIError(
                f"{self.plugin_id}: this context is closed; the plugin has been disabled or unloaded"
            )

    def close(self) -> None:
        """Remove every subscription this plugin made and mark the context closed."""
        while self._subscriptions:
            unsubscribe = self._subscriptions.pop()
            try:
                unsubscribe()
            except Exception:  # pragma: no cover - defensive
                self.logger.debug("Unsubscribe failed during plugin teardown", exc_info=True)
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed
