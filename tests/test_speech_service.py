"""Tests for the screen reader announcement path.

The defect these guard: the Orca/Linda proxy was built once in __init__, so if the
session bus was not up yet, or the reader started after NVGram, every announcement
for the rest of the session was dropped with no second attempt.
"""

from __future__ import annotations

import asyncio
import sys
import types
from typing import Any

from nvgram.a11y.speech import SpeechService
from nvgram.core.event_bus import EventBus


class _FakeProxy:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def call_sync(self, *args: Any) -> None:
        self.calls.append(args)


class _FakeGLib:
    @staticmethod
    def Variant(signature: str, value: Any) -> tuple[str, Any]:  # noqa: N802 - mirrors GLib
        return (signature, value)


def _install_fake_gi(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    gi_module = types.ModuleType("gi")
    repository = types.ModuleType("gi.repository")
    repository.GLib = _FakeGLib  # type: ignore[attr-defined]
    gi_module.repository = repository  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "gi", gi_module)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)


def test_a_reader_that_appears_later_is_picked_up(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proxy = _FakeProxy()
    attempts: list[int] = []

    def _fake_init(self: SpeechService) -> Any:
        attempts.append(1)
        self._orca_proxy = proxy
        return proxy

    monkeypatch.setattr(SpeechService, "_init_linux_screen_reader", _fake_init)
    service = SpeechService(EventBus())
    assert attempts == [1]

    # A session where the bus was not up at startup.
    service._orca_proxy = None
    assert service._screen_reader_proxy() is proxy
    assert attempts == [1, 1], "the proxy should be rebuilt on demand, once"
    assert service._screen_reader_proxy() is proxy
    assert attempts == [1, 1], "an existing proxy must not be rebuilt"


def test_speak_is_quiet_when_no_reader_can_be_reached(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(SpeechService, "_init_linux_screen_reader", lambda self: None)
    service = SpeechService(EventBus())
    asyncio.run(service.speak("nothing should break"))
    assert service._orca_proxy is None


def test_announcement_reaches_a_reader_found_later(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _install_fake_gi(monkeypatch)
    proxy = _FakeProxy()
    monkeypatch.setattr(SpeechService, "_init_linux_screen_reader", lambda self: proxy)
    service = SpeechService(EventBus())
    service._orca_proxy = None  # the reader was not running at startup

    asyncio.run(service.speak("Connected"))

    assert proxy.calls == [
        ("PresentMessage", ("(s)", ("Connected",)), 0, 500, None),
    ], "the announcement never reached the screen reader"
