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


def test_credential_store_env_fallback(tmp_path: Path, monkeypatch) -> None:
    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)
    monkeypatch.delenv("NVGRAM_API_ID", raising=False)
    monkeypatch.delenv("NVGRAM_API_HASH", raising=False)
    assert store.get_credentials() is None

    monkeypatch.setenv("NVGRAM_API_ID", "555111")
    monkeypatch.setenv("NVGRAM_API_HASH", "env_hash_abc")
    assert store.get_credentials() == ApiCredentials(api_id=555111, api_hash="env_hash_abc")

    # User-saved credentials take precedence over env vars
    store.save_credentials(ApiCredentials(api_id=111222, api_hash="user_hash"))
    assert store.get_credentials() == ApiCredentials(api_id=111222, api_hash="user_hash")


def test_legacy_plaintext_is_kept_when_the_migration_cannot_save(
    tmp_path: Path, monkeypatch
) -> None:
    """The plaintext file is the only copy left if saving fails, so it must survive."""
    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)
    legacy = tmp_path / "nvgram" / "credentials.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"api_id": 424242, "api_hash": "legacy_hash"}', encoding="utf-8")

    def _fail(_creds: ApiCredentials) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save_credentials", _fail)

    assert store.get_credentials() == ApiCredentials(api_id=424242, api_hash="legacy_hash")
    assert legacy.exists(), "the only copy of the credentials was deleted after a failed save"


def test_legacy_plaintext_is_removed_after_a_successful_migration(
    tmp_path: Path, monkeypatch
) -> None:
    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)
    legacy = tmp_path / "nvgram" / "credentials.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"api_id": 777, "api_hash": "old_hash"}', encoding="utf-8")

    assert store.get_credentials() == ApiCredentials(api_id=777, api_hash="old_hash")
    assert not legacy.exists(), "the plaintext file should be gone once it is migrated"
    assert (tmp_path / "nvgram" / "credentials.enc").exists()
    assert store.get_credentials() == ApiCredentials(api_id=777, api_hash="old_hash")


def test_encrypted_save_is_atomic(tmp_path: Path, monkeypatch) -> None:
    """A save that fails partway must leave the previous credentials intact."""
    import os as _os

    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)
    store.save_credentials(ApiCredentials(api_id=1, api_hash="first"))
    before = store._enc_path.read_bytes()

    def _boom(_src, _dst):  # type: ignore[no-untyped-def]
        raise OSError("crash before the rename")

    monkeypatch.setattr(_os, "replace", _boom)
    try:
        store.save_credentials(ApiCredentials(api_id=2, api_hash="second"))
    except OSError:
        pass
    else:  # pragma: no cover - the patch is meant to raise
        raise AssertionError("the failed save did not raise")
    monkeypatch.setattr(_os, "replace", _os.replace)

    assert store._enc_path.read_bytes() == before, "a failed save damaged the stored credentials"
    assert store.get_credentials() == ApiCredentials(api_id=1, api_hash="first")
    assert not list((tmp_path / "nvgram").glob("*.tmp")), "a temporary file was left behind"


def test_a_failing_vault_does_not_abort_the_credential_lookup(
    tmp_path: Path, monkeypatch
) -> None:
    """A locked secret service must not stop the app from starting."""

    class _BrokenVault:
        def get(self) -> ApiCredentials | None:
            raise RuntimeError("collection is locked")

        def set(self, creds: ApiCredentials) -> None:
            raise RuntimeError("collection is locked")

        def clear(self) -> None:
            raise RuntimeError("collection is locked")

    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: _BrokenVault())
    store.save_credentials(ApiCredentials(api_id=31337, api_hash="fallback_hash"))

    assert store.get_credentials() == ApiCredentials(api_id=31337, api_hash="fallback_hash")
