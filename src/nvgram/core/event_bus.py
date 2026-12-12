"""Typed, thread-safe, async-first EventBus with UI marshaling support."""

from __future__ import annotations

import asyncio
import inspect
import logging
import weakref
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from nvgram.core.events import DomainEvent

logger = logging.getLogger(__name__)

E = TypeVar("E", bound=DomainEvent)
Handler = Callable[[E], Awaitable[None] | None]
UIDispatcher = Callable[[Callable[[], None]], None]


@dataclass(slots=True)
class _Subscription:
    callback_ref: Callable[[], Handler | None]
    is_async: bool
    marshal_to_ui: bool


class EventBus:
    """Decoupled pub/sub event bus bridging asyncio services and any UI toolkit."""

    def __init__(self, ui_dispatcher: UIDispatcher | None = None) -> None:
        self._subscribers: dict[type[DomainEvent], list[_Subscription]] = defaultdict(list)
        self._ui_dispatcher = ui_dispatcher
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Register the asyncio loop so background C/audio threads can safely publish_soon."""
        self._loop = loop

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        """The asyncio loop services run on, once the application registered it."""
        return self._loop

    def set_ui_dispatcher(self, ui_dispatcher: UIDispatcher | None) -> None:
        """Register the UI thread marshaler (e.g., wx.CallAfter) without importing wx."""
        self._ui_dispatcher = ui_dispatcher

    def subscribe(
        self,
        event_type: type[E],
        handler: Handler[E],
        *,
        weak: bool = True,
        marshal_to_ui: bool = False,
    ) -> Callable[[], None]:
        """Subscribe a sync or async handler to an event type.

        Returns an unsubscribe callable.
        """
        is_async = inspect.iscoroutinefunction(handler)
        if weak and inspect.ismethod(handler):
            ref: Callable[[], Handler | None] = weakref.WeakMethod(handler)
        elif weak and not inspect.isfunction(handler):
            ref = weakref.ref(handler)
        else:
            ref = lambda h=handler: h  # noqa: E731

        sub = _Subscription(
            callback_ref=ref,
            is_async=is_async,
            marshal_to_ui=marshal_to_ui,
        )
        self._subscribers[event_type].append(sub)

        def unsubscribe() -> None:
            subs = self._subscribers.get(event_type)
            if subs and sub in subs:
                subs.remove(sub)

        return unsubscribe

    def subscribe_ui(self, event_type: type[E], handler: Callable[[E], None]) -> Callable[[], None]:
        """Convenience helper for UI views: weakref-safe and marshaled to the UI thread."""
        return self.subscribe(event_type, handler, weak=True, marshal_to_ui=True)

    async def publish(self, event: DomainEvent) -> None:
        """Publish an event to all matching subscribers (exact type + superclasses)."""
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        subs_to_run: list[_Subscription] = []
        for cls in type(event).__mro__:
            if issubclass(cls, DomainEvent):
                subs_to_run.extend(self._subscribers.get(cls, ()))

        if not subs_to_run:
            return

        async with asyncio.TaskGroup() as tg:
            for sub in subs_to_run:
                handler = sub.callback_ref()
                if handler is None:
                    self._prune_dead_refs(type(event))
                    continue

                if sub.marshal_to_ui and self._ui_dispatcher is not None:
                    self._ui_dispatcher(lambda h=handler, ev=event: self._safe_sync_call(h, ev))
                elif sub.is_async:
                    tg.create_task(self._safe_async_call(handler, event))
                else:
                    self._safe_sync_call(handler, event)

    def publish_soon(self, event: DomainEvent) -> None:
        """Schedule an event publication safely from either the asyncio thread or a C/audio thread."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is not None:
            task = running.create_task(self.publish(event))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)
        elif self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self.publish_soon, event)

    def _prune_dead_refs(self, event_type: type[DomainEvent]) -> None:
        for cls in event_type.__mro__:
            if cls in self._subscribers:
                self._subscribers[cls] = [
                    s for s in self._subscribers[cls] if s.callback_ref() is not None
                ]

    @staticmethod
    def _safe_sync_call(handler: Handler, event: DomainEvent) -> None:
        try:
            handler(event)
        except Exception:
            logger.exception("Error in sync subscriber %r for %s", handler, type(event).__name__)

    @staticmethod
    async def _safe_async_call(handler: Handler, event: DomainEvent) -> None:
        try:
            result = handler(event)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Error in async subscriber %r for %s", handler, type(event).__name__)
