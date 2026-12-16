"""NVGram — Accessible, event-driven Telegram client."""

from __future__ import annotations

__version__ = "2.0.2"
EDITION = "Integrated"
APP_TITLE = f"NVGram {EDITION} {__version__}"


def main() -> int:
    import sys

    if sys.argv[1:2] == ["--call"]:
        from nvgram.core.credentials import CredentialStore
        from nvgram.core.protocol import CALL_ACTIONS, SingleInstanceBridge

        if len(sys.argv) != 3 or sys.argv[2] not in CALL_ACTIONS:
            print("Usage: nvgram --call " + "|".join(CALL_ACTIONS), file=sys.stderr)
            return 2
        bridge = SingleInstanceBridge(CredentialStore().data_dir)
        return 0 if bridge.try_send([], action=sys.argv[2], focus=False) else 1

    from nvgram.app import NVGramApp

    return NVGramApp().run()
