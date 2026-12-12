"""NVGram — Accessible, event-driven Telegram client."""

from __future__ import annotations


def main() -> int:
    from nvgram.app import NVGramApp

    return NVGramApp().run()
