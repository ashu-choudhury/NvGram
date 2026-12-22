"""Plugin API versioning.

The plugin API has its own version, independent of the application version.
``API_VERSION`` only changes when the public contract in ``nvgram.api`` breaks.
A plugin declares the API version it was written against in its ``plugin.json``
and NVGram refuses to load one written for a newer API.
"""

from __future__ import annotations

#: The plugin API version this build of NVGram implements.
API_VERSION = 1

#: Human readable name of the contract, used in errors and docs.
API_NAME = "nvgram.api"


def describe_api() -> str:
    """Return a short ``name/version`` string for logs and error messages."""
    return f"{API_NAME}/{API_VERSION}"
