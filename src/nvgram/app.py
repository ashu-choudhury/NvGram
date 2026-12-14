"""NVGram application runner bridging the asyncio/uvloop thread and wxPython main thread."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from typing import Any

import wx

from nvgram.a11y.speech import SpeechService
from nvgram.core.credentials import CredentialStore
from nvgram.core.event_bus import EventBus
from nvgram.core.events import AuthStage, AuthStateChanged
from nvgram.core.tdlib_gateway import TDLibGateway
from nvgram.media.audio_service import AudioService
from nvgram.media.call_service import CallService
from nvgram.services.auth_service import AuthService
from nvgram.services.chat_service import ChatService
from nvgram.services.client_service import ClientService
from nvgram.services.message_service import MessageService
from nvgram.services.secret_chat_service import SecretChatService
from nvgram.services.settings_service import SettingsService
from nvgram.ui.login_frame import LoginFrame
from nvgram.ui.main_frame import MainFrame


class NVGramApp:
    """Orchestrates the background asyncio engine and the wxPython GUI."""

    def __init__(self) -> None:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
        logging.getLogger("nvgram.media").setLevel(logging.DEBUG)
        self.wx_app = wx.App(False)
        self.bus = EventBus(ui_dispatcher=wx.CallAfter)
        self.creds = CredentialStore()
        self.gateway = TDLibGateway(bus=self.bus)
        self.client_svc = ClientService(bus=self.bus)
        self.auth_svc = AuthService(gateway=self.gateway, bus=self.bus, credentials=self.creds)
        self.chat_svc = ChatService(gateway=self.gateway, bus=self.bus, client=self.client_svc)
        self.msg_svc = MessageService(gateway=self.gateway)
        self.secret_svc = SecretChatService(gateway=self.gateway)
        self.settings_svc = SettingsService(gateway=self.gateway, data_dir=self.creds.data_dir)
        self.call_svc = CallService(gateway=self.gateway, bus=self.bus)
        self.audio_svc = AudioService(
            bus=self.bus,
            earcons_enabled=self.settings_svc.prefs.earcons_enabled,
            client=self.client_svc,
        )
        self.speech_svc = SpeechService(
            bus=self.bus, enabled=self.settings_svc.prefs.speech_enabled
        )

        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._login_frame: LoginFrame | None = None
        self._main_frame: MainFrame | None = None

        self.bus.subscribe_ui(AuthStateChanged, self._on_auth_state)

    def run_async(self, coro: Any) -> Any:
        """Schedule a coroutine on the background asyncio loop from the wxPython thread.

        Returns the ``concurrent.futures.Future`` for the coroutine so callers that
        need the result (for example joining a voice chat before opening its
        window) can attach a done-callback.
        """
        self._loop_ready.wait()
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _on_auth_state(self, event: AuthStateChanged) -> None:
        if event.stage == AuthStage.READY:
            if self._login_frame is not None:
                self._login_frame.Destroy()
                self._login_frame = None
            if self._main_frame is None:
                self._main_frame = MainFrame(
                    bus=self.bus,
                    client=self.client_svc,
                    auth_svc=self.auth_svc,
                    chat_svc=self.chat_svc,
                    msg_svc=self.msg_svc,
                    secret_svc=self.secret_svc,
                    settings_svc=self.settings_svc,
                    call_svc=self.call_svc,
                    audio_svc=self.audio_svc,
                    run_async=self.run_async,
                )
                self._main_frame.Show()
        elif event.stage in (
            AuthStage.NEED_CREDENTIALS,
            AuthStage.WAIT_PHONE_NUMBER,
            AuthStage.WAIT_CODE,
            AuthStage.WAIT_PASSWORD,
            AuthStage.WAIT_QR_CONFIRMATION,
        ):
            if self._main_frame is not None:
                self._main_frame.Destroy()
                self._main_frame = None
            if self._login_frame is None:
                self._login_frame = LoginFrame(
                    bus=self.bus,
                    auth=self.auth_svc,
                    run_async=self.run_async,
                )
                self._login_frame.Show()

    def _start_asyncio_thread(self) -> threading.Thread:
        def runner() -> None:
            if sys.platform != "win32":
                import uvloop

                loop = uvloop.new_event_loop()
            else:
                loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self.bus.set_event_loop(loop)
            self._loop_ready.set()
            loop.create_task(self.gateway.start())
            loop.run_forever()

        t = threading.Thread(target=runner, name="nvgram-asyncio", daemon=True)
        t.start()
        return t

    def run(self) -> int:
        # Start asyncio/uvloop thread first so run_async never blocks the GUI thread.
        self._start_asyncio_thread()
        self._loop_ready.wait(timeout=2.0)

        # Show initial LoginFrame ("Loading...") so wx.App.MainLoop() stays alive
        # while TDLib initializes and emits AuthStateChanged.
        self._login_frame = LoginFrame(
            bus=self.bus,
            auth=self.auth_svc,
            run_async=self.run_async,
        )
        self._login_frame.Show()
        self.wx_app.MainLoop()
        if self._loop is not None:
            fut = asyncio.run_coroutine_threadsafe(self.gateway.stop(), self._loop)
            try:
                fut.result(timeout=2.0)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
        return 0
