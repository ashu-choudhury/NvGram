"""Tests for the typed async EventBus and UI marshaling."""

from __future__ import annotations

import gc

import pytest

from nvgram.core.event_bus import EventBus
from nvgram.core.events import DomainEvent, SpeechAnnounceRequested


class _DummyUIView:
    def __init__(self) -> None:
        self.received: list[str] = []

    def on_speech(self, event: SpeechAnnounceRequested) -> None:
        self.received.append(event.text)


@pytest.mark.asyncio
async def test_event_bus_async_and_sync_delivery() -> None:
    bus = EventBus()
    seen: list[str] = []

    async def async_handler(ev: SpeechAnnounceRequested) -> None:
        seen.append(f"async:{ev.text}")

    def sync_handler(ev: DomainEvent) -> None:
        seen.append(f"base:{type(ev).__name__}")

    bus.subscribe(SpeechAnnounceRequested, async_handler, weak=False)
    bus.subscribe(DomainEvent, sync_handler, weak=False)

    await bus.publish(SpeechAnnounceRequested(text="Hello NVGram"))
    assert "async:Hello NVGram" in seen
    assert "base:SpeechAnnounceRequested" in seen


@pytest.mark.asyncio
async def test_event_bus_ui_marshaling_and_weakref_cleanup() -> None:
    dispatch_count = 0

    def ui_dispatch(fn: object) -> None:
        nonlocal dispatch_count
        dispatch_count += 1
        fn()  # type: ignore[operator]

    bus = EventBus(ui_dispatcher=ui_dispatch)

    view = _DummyUIView()
    bus.subscribe_ui(SpeechAnnounceRequested, view.on_speech)

    await bus.publish(SpeechAnnounceRequested(text="First"))
    assert view.received == ["First"]
    assert dispatch_count == 1

    # Drop view and ensure weakref cleans up without error
    del view
    gc.collect()
    await bus.publish(SpeechAnnounceRequested(text="Second"))
    assert dispatch_count == 1
