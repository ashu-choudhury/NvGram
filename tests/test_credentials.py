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


def test_credential_store_env_and_embedded_fallback(tmp_path: Path, monkeypatch) -> None:
    import sys
    import types

    store = CredentialStore(data_dir=tmp_path / "nvgram")
    monkeypatch.setattr(store, "_get_native_vault", lambda: None)
    monkeypatch.delenv("NVGRAM_API_ID", raising=False)
    monkeypatch.delenv("NVGRAM_API_HASH", raising=False)

    # Generate an encrypted embedded module into tmp_path and load it via sys.modules
    import importlib.util

    embed_script = Path(__file__).resolve().parent.parent / "packaging" / "embed_creds.py"
    spec = importlib.util.spec_from_file_location("embed_creds", embed_script)
    assert spec and spec.loader
    embed_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(embed_mod)

    out_file = tmp_path / "_embedded_creds.py"
    embed_mod.generate_embedded_module(987654, "embedded_hash_xyz", target_path=out_file)
    raw_src = out_file.read_text(encoding="utf-8")
    assert "987654" not in raw_src
    assert "embedded_hash_xyz" not in raw_src

    mod_spec = importlib.util.spec_from_file_location("nvgram.core._embedded_creds", out_file)
    assert mod_spec and mod_spec.loader
    fake_embedded = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(fake_embedded)
    monkeypatch.setitem(sys.modules, "nvgram.core._embedded_creds", fake_embedded)

    assert store.get_credentials() == ApiCredentials(api_id=987654, api_hash="embedded_hash_xyz")

    # Runtime env vars take precedence over embedded credentials
    monkeypatch.setenv("NVGRAM_API_ID", "555111")
    monkeypatch.setenv("NVGRAM_API_HASH", "env_hash_abc")
    assert store.get_credentials() == ApiCredentials(api_id=555111, api_hash="env_hash_abc")

    # User-saved credentials take precedence over both env and embedded
    store.save_credentials(ApiCredentials(api_id=111222, api_hash="user_hash"))
    assert store.get_credentials() == ApiCredentials(api_id=111222, api_hash="user_hash")

    assert isinstance(fake_embedded, types.ModuleType)

    # .env loading in embed_creds does not override already-set env vars
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        '# comment\nNVGRAM_API_ID=777888\nNVGRAM_API_HASH="dotenv_hash"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("NVGRAM_API_ID", raising=False)
    monkeypatch.setenv("NVGRAM_API_HASH", "keep_existing")
    embed_mod._load_dotenv(dotenv_file)
    assert embed_mod.os.environ["NVGRAM_API_ID"] == "777888"
    assert embed_mod.os.environ["NVGRAM_API_HASH"] == "keep_existing"
