"""Non-polling asyncio gateway over TDLib (tdjson) using msgspec."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from typing import Any, Protocol

import msgspec
import tdjson

from nvgram.core import send_diagnostics
from nvgram.core.event_bus import EventBus
from nvgram.core.events import RateLimited, TDLibUpdateEvent

logger = logging.getLogger(__name__)


# Longest FLOOD_WAIT we will sit on inside one request. Anything longer is
# surfaced instead: a list that sits dead for minutes is worse than an error.
FLOOD_WAIT_MAX_SECONDS = 60


class TDLibError(Exception):
    """Raised when TDLib responds to a request with an error object."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"TDLib error {code}: {message}")
        self.code = code
        self.message = message

    @property
    def flood_wait_seconds(self) -> int | None:
        """Seconds Telegram asked us to wait, per its own error, or None.

        Telegram's documented rate-limit error carries the wait in the message,
        for example "Too Many Requests: retry after 12". We use that number and
        nothing of our own.
        """
        if self.code != 429:
            return None
        match = re.search(r"retry after (\d+)", self.message)
        if match is None:
            return None
        try:
            return int(match.group(1))
        except ValueError:
            return None


class TDLibTransport(Protocol):
    """Transport abstraction over tdjson for testability and clean boundaries."""

    def create_client_id(self) -> int: ...
    def send(self, client_id: int, request: bytes) -> None: ...
    def receive(self, timeout: float) -> bytes | None: ...
    def execute(self, request: bytes) -> bytes | None: ...


class TdJsonTransport:
    """Production transport backed by official TDLib C++ bindings (tdjson)."""

    def create_client_id(self) -> int:
        return tdjson.td_create_client_id()

    def send(self, client_id: int, request: bytes) -> None:
        tdjson.td_send(client_id, request)

    def receive(self, timeout: float) -> bytes | None:
        return tdjson.td_receive(timeout)

    def execute(self, request: bytes) -> bytes | None:
        return tdjson.td_execute(request)


class TDLibGateway:
    """Async, non-polling bridge between TDLib's C++ event loop and the EventBus."""

    def __init__(
        self,
        bus: EventBus,
        transport: TDLibTransport | None = None,
        receive_timeout: float = 1.0,
    ) -> None:
        self._bus = bus
        self._transport = transport or TdJsonTransport()
        self._receive_timeout = receive_timeout
        self._client_id: int | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._update_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._running = False
        self._reader_task: asyncio.Task[None] | None = None
        self._dispatch_task: asyncio.Task[None] | None = None
        self._encoder = msgspec.json.Encoder()
        self._decoder = msgspec.json.Decoder()

    @property
    def client_id(self) -> int | None:
        return self._client_id

    def configure_logging(self, verbosity_level: int = 1) -> None:
        """Reduce TDLib's internal C++ stdout log noise before starting."""
        self.execute({"@type": "setLogVerbosityLevel", "new_verbosity_level": verbosity_level})

    def execute(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Run a synchronous TDLib utility call (e.g., setLogVerbosityLevel, getOption)."""
        raw = self._transport.execute(self._encoder.encode(payload))
        if raw is None:
            return None
        return self._decoder.decode(raw)

    async def start(self) -> None:
        """Initialize TDLib client and start the single non-polling receiver task."""
        if self._running:
            return
        self.configure_logging(1)
        self._client_id = self._transport.create_client_id()
        self._running = True
        self._dispatch_task = asyncio.create_task(self._dispatch_loop(), name="tdlib-dispatch")
        self._reader_task = asyncio.create_task(self._receive_loop(), name="tdlib-receiver")
        # Trigger TDLib's initial authorizationStateWaitTdlibParameters update
        self.send({"@type": "getOption", "name": "version"})

    async def stop(self) -> None:
        """Gracefully close TDLib and cancel pending futures."""
        if not self._running:
            return
        if self._client_id is not None:
            self.send({"@type": "close"})
        self._running = False
        tasks = [t for t in (self._reader_task, self._dispatch_task) if t is not None]
        if tasks:
            # Give both loops a moment to finish, then cancel and actually wait for
            # the cancellation. A cancelled task that is never awaited is leaked and
            # produces "Task was destroyed but it is pending" on shutdown.
            _done, pending = await asyncio.wait(tasks, timeout=2.5)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = None
        self._dispatch_task = None
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    def send(self, payload: dict[str, Any]) -> None:
        """Fire-and-forget a JSON command to TDLib (safe from any thread)."""
        if self._client_id is None:
            raise RuntimeError("TDLibGateway has not been started")
        self._transport.send(self._client_id, msgspec.json.encode(payload))

    async def request(
        self,
        payload: dict[str, Any],
        *,
        retry_flood_wait: bool = False,
    ) -> dict[str, Any]:
        """Send a TDLib command and await its correlated response via @extra.

        ``retry_flood_wait`` is for read-only calls: when Telegram answers with
        its documented rate-limit error, wait exactly as long as it asked and
        try once more. A second refusal is raised rather than looped, and waits
        longer than FLOOD_WAIT_MAX_SECONDS are raised immediately. Sends leave
        this off: a visible error is better than a possible duplicate message.

        Every send is also written to the send-diagnostics log (see
        ``nvgram.core.send_diagnostics``), which changes nothing about the call.
        """
        diag = send_diagnostics.attempt(payload, retry_flood_wait)
        try:
            result = await self._request_with_flood_wait(payload, retry_flood_wait, diag)
        except BaseException as err:
            send_diagnostics.outcome(diag, error=err)
            raise
        send_diagnostics.outcome(diag, result=result)
        return result

    async def _request_with_flood_wait(
        self,
        payload: dict[str, Any],
        retry_flood_wait: bool,
        diag: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            return await self._request_once(payload)
        except TDLibError as err:
            wait = err.flood_wait_seconds
            if not retry_flood_wait or wait is None:
                raise
            if wait > FLOOD_WAIT_MAX_SECONDS:
                logger.warning(
                    "TDLib rate limit asks for %ss on %s; surfacing it instead of waiting",
                    wait,
                    payload.get("@type"),
                )
                raise
            logger.warning(
                "TDLib rate limit: waiting %ss before retrying %s", wait, payload.get("@type")
            )
            await self._bus.publish(RateLimited(wait))
            send_diagnostics.retried(diag)
            try:
                await asyncio.sleep(wait)
                return await self._request_once(payload)
            finally:
                # Cleared whether the retry worked or not, so nothing is left
                # showing a wait that is over.
                await self._bus.publish(RateLimited(0))

    async def _request_once(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._client_id is None:
            raise RuntimeError("TDLibGateway has not been started")
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        body = {**payload, "@extra": req_id}
        try:
            self._transport.send(self._client_id, self._encoder.encode(body))
            return await fut
        finally:
            # Always drop the correlation entry. Without this, a request whose
            # caller was cancelled, or whose send raised, stays in _pending for the
            # life of the process: one leaked future per cancelled request.
            self._pending.pop(req_id, None)

    async def _receive_loop(self) -> None:
        """Block on td_receive in a worker thread; wakes immediately on TDLib updates."""
        while self._running:
            try:
                raw = await asyncio.to_thread(self._transport.receive, self._receive_timeout)
                if raw is None:
                    continue
                msg = self._decoder.decode(raw)
                self._handle_incoming(msg)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Unexpected error in TDLib receive loop")

    def _handle_incoming(self, msg: dict[str, Any]) -> None:
        extra = msg.get("@extra")
        if isinstance(extra, str) and extra in self._pending:
            fut = self._pending.pop(extra)
            if not fut.done():
                if msg.get("@type") == "error":
                    fut.set_exception(
                        TDLibError(int(msg.get("code", 0)), str(msg.get("message", "Unknown error")))
                    )
                else:
                    fut.set_result(msg)
            return

        if msg.get("@type"):
            self._update_queue.put_nowait(msg)

    async def _dispatch_loop(self) -> None:
        """Publish queued TDLib updates in strict FIFO order without blocking _receive_loop."""
        while self._running or not self._update_queue.empty():
            try:
                msg = await asyncio.wait_for(self._update_queue.get(), timeout=0.2)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            msg_type = str(msg.get("@type", ""))
            if msg_type:
                try:
                    await self._bus.publish(TDLibUpdateEvent(update_type=msg_type, data=msg))
                except Exception:
                    logger.exception("Error dispatching TDLib update %s", msg_type)
