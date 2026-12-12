"""Tests for secure CredentialStore (OS vault + AES-256-GCM encrypted fallback)."""

from __future__ import annotations

from pathlib import Path

from nvgram.core.credentials import ApiCredentials, CredentialStore


def test_credential_store_encrypted_roundtrip_and_no_plaintext(
    tmp_path: Path, monkeypatch
) -> None:
    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)

    assert store.is_first_launch() is True
    assert store.get_credentials() is None

    store.save_credentials(ApiCredentials(api_id=123456, api_hash="super_secret_hash"))
    store.ensure_directories()

    assert store.is_first_launch() is False
    assert store.get_credentials() == ApiCredentials(api_id=123456, api_hash="super_secret_hash")

    # Ensure no plaintext file exists and encrypted blob does not contain secret in clear
    assert not (tmp_path / "nvgram" / "credentials.json").exists()
    enc_bytes = (tmp_path / "nvgram" / "credentials.enc").read_bytes()
    assert b"super_secret_hash" not in enc_bytes

    store.clear_credentials()
    assert store.get_credentials() is None
    assert store.is_first_launch() is True
