"""Module entry point for ``python -m nvgram``."""

from __future__ import annotations

import sys

from nvgram import main

if __name__ == "__main__":
    raise SystemExit(main())
