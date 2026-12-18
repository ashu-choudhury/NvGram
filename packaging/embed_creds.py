"""Build-time helper to embed encrypted Telegram API credentials into NVGram.

Reads ``NVGRAM_API_ID`` and ``NVGRAM_API_HASH`` from the environment and
generates ``src/nvgram/core/_embedded_creds.py`` (which is gitignored) using
AES-256-GCM with a fresh random per-build key and XOR mask so that neither
git nor compiled binary ``strings`` contain plaintext credentials.

Usage:
    python packaging/embed_creds.py          # generate if env vars are set
    python packaging/embed_creds.py --clear  # remove generated module
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TARGET_PATH = _REPO_ROOT / "src" / "nvgram" / "core" / "_embedded_creds.py"
_AAD = b"nvgram-embedded-v1"


def generate_embedded_module(
    api_id: int,
    api_hash: str,
    target_path: Path = _TARGET_PATH,
) -> Path:
    """Encrypt and write build-time API credentials to *target_path*."""
    key = secrets.token_bytes(32)
    mask = secrets.token_bytes(32)
    masked_key = bytes(k ^ m for k, m in zip(key, mask, strict=True))
    nonce = secrets.token_bytes(12)
    payload = json.dumps({"api_id": api_id, "api_hash": api_hash.strip()}).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, payload, _AAD)

    content = f'''"""Auto-generated at build time by packaging/embed_creds.py. Do not commit."""

from __future__ import annotations

import json

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_MASK = {mask!r}
_KEY_PART = {masked_key!r}
_NONCE = {nonce!r}
_BLOB = {ciphertext!r}
_AAD = {_AAD!r}


def get_embedded_credentials() -> tuple[int, str] | None:
    """Decrypt and return ``(api_id, api_hash)`` embedded at build time."""
    try:
        key = bytes(k ^ m for k, m in zip(_KEY_PART, _MASK, strict=True))
        raw = AESGCM(key).decrypt(_NONCE, _BLOB, _AAD)
        data = json.loads(raw.decode("utf-8"))
        api_id = int(data["api_id"])
        api_hash = str(data["api_hash"]).strip()
        if api_id > 0 and api_hash:
            return api_id, api_hash
    except Exception:
        pass
    return None
'''
    target_path.write_text(content, encoding="utf-8")
    return target_path


def clear_embedded_module(target_path: Path = _TARGET_PATH) -> None:
    """Remove generated embedded credentials module if present."""
    target_path.unlink(missing_ok=True)


def _load_dotenv(dotenv_path: Path = _REPO_ROOT / ".env") -> None:
    """Load key=value pairs from *dotenv_path* without overriding existing env vars."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Embed build-time Telegram API credentials.")
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Remove generated _embedded_creds.py and exit.",
    )
    args = parser.parse_args(argv)

    if args.clear:
        clear_embedded_module()
        return 0

    _load_dotenv()
    raw_id = os.environ.get("NVGRAM_API_ID", "").strip()
    raw_hash = os.environ.get("NVGRAM_API_HASH", "").strip()
    if not raw_id or not raw_hash:
        clear_embedded_module()
        print("NVGRAM_API_ID / NVGRAM_API_HASH not set; building without embedded API credentials.")
        return 0

    try:
        api_id = int(raw_id)
    except ValueError as exc:
        raise SystemExit(f"Invalid NVGRAM_API_ID {raw_id!r}: must be an integer") from exc

    if api_id <= 0:
        raise SystemExit("Invalid NVGRAM_API_ID: must be positive")

    out = generate_embedded_module(api_id=api_id, api_hash=raw_hash)
    print(f"Embedded encrypted API credentials into {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
