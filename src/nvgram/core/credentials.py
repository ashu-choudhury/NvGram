"""OS-native credential storage (SecretStorage/Keychain/WinVault) with AES-256-GCM encrypted fallback."""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import msgspec
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from platformdirs import user_data_dir

logger = logging.getLogger(__name__)

SERVICE_NAME = "nvgram"
_KEY_API_ID = "telegram_api_id"
_KEY_API_HASH = "telegram_api_hash"


@dataclass(slots=True, frozen=True)
class ApiCredentials:
    """Telegram API application credentials."""

    api_id: int
    api_hash: str


class CredentialStore:
    """Manages secure OS-native credential storage (never plaintext) and TDLib paths."""

    def __init__(
        self,
        data_dir: Path | None = None,
        service_name: str = SERVICE_NAME,
    ) -> None:
        self.data_dir = data_dir or Path(user_data_dir("nvgram", "nvgram"))
        self.service_name = service_name
        self._enc_path = self.data_dir / "credentials.enc"
        self._legacy_plain_path = self.data_dir / "credentials.json"

    @property
    def database_dir(self) -> Path:
        """Directory where TDLib stores its encrypted SQLite database."""
        return self.data_dir / "tdlib_db"

    @property
    def files_dir(self) -> Path:
        """Directory where TDLib stores downloaded media and voice notes."""
        return self.data_dir / "tdlib_files"

    def ensure_directories(self) -> None:
        """Create required application data directories with owner-only permissions."""
        for directory in (self.data_dir, self.database_dir, self.files_dir):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass

    # --- Native Vault Helpers (Zero GLib/libsecret on Linux) ---

    def _get_native_vault(self) -> AnyVault | None:
        if sys.platform.startswith("linux"):
            try:
                import secretstorage

                conn = secretstorage.dbus_init()
                collection = secretstorage.get_default_collection(conn)
                if collection.is_locked():
                    collection.unlock()
                return _SecretStorageVault(conn, collection, self.service_name)
            except Exception:
                return None

        try:
            import keyring
            import keyring.errors

            return _KeyringVault(keyring, self.service_name)
        except Exception:
            return None

    # --- AES-256-GCM Encrypted Store (when no SecretService daemon is running) ---

    @staticmethod
    def _derive_key(salt: bytes) -> bytes:
        machine_id = b"nvgram-default-machine"
        mid_path = Path("/etc/machine-id")
        if mid_path.exists():
            machine_id = mid_path.read_bytes().strip()
        uid = str(os.getuid()).encode("utf-8") if hasattr(os, "getuid") else b"0"
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=200_000,
        )
        return kdf.derive(machine_id + b":" + uid)

    def _encrypt_save(self, creds: ApiCredentials) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass
        salt = os.urandom(16)
        nonce = os.urandom(12)
        key = self._derive_key(salt)
        plaintext = msgspec.json.encode(
            {"api_id": creds.api_id, "api_hash": creds.api_hash.strip()}
        )
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, b"nvgram-creds-v1")
        blob = salt + nonce + ciphertext
        # Write beside the target and rename over it. A crash or a full disk halfway
        # through a direct write leaves a truncated file, and the credentials are the
        # only copy: the app would then ask for the API ID and hash again on every
        # launch, with the broken file still in the way.
        tmp_path = self._enc_path.with_name(self._enc_path.name + ".tmp")
        try:
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._enc_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        try:
            os.chmod(self._enc_path, 0o600)
        except OSError:
            pass

    def _decrypt_load(self) -> ApiCredentials | None:
        if not self._enc_path.exists():
            return None
        try:
            blob = self._enc_path.read_bytes()
            if len(blob) < 29:
                return None
            salt, nonce, ciphertext = blob[:16], blob[16:28], blob[28:]
            key = self._derive_key(salt)
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, b"nvgram-creds-v1")
            data = msgspec.json.decode(plaintext)
            return ApiCredentials(api_id=int(data["api_id"]), api_hash=str(data["api_hash"]).strip())
        except Exception:
            return None

    def _migrate_legacy_plaintext(self) -> ApiCredentials | None:
        if not self._legacy_plain_path.exists():
            return None
        try:
            data = msgspec.json.decode(self._legacy_plain_path.read_bytes())
            creds = ApiCredentials(api_id=int(data["api_id"]), api_hash=str(data["api_hash"]).strip())
        except Exception:
            # Unreadable, so there is nothing worth keeping.
            self._legacy_plain_path.unlink(missing_ok=True)
            return None
        try:
            self.save_credentials(creds)
        except Exception:
            # The save failed, which makes this plaintext file the only copy of the
            # credentials left on disk. Keep it and carry on with what we parsed
            # instead of deleting the user's way back in.
            logger.warning("Could not migrate the plaintext credentials file; keeping it", exc_info=True)
            return creds
        self._legacy_plain_path.unlink(missing_ok=True)
        return creds

    @staticmethod
    def _from_env() -> ApiCredentials | None:
        raw_id = os.environ.get("NVGRAM_API_ID", "").strip()
        raw_hash = os.environ.get("NVGRAM_API_HASH", "").strip()
        if not raw_id or not raw_hash:
            return None
        try:
            api_id = int(raw_id)
        except ValueError:
            return None
        if api_id <= 0:
            return None
        return ApiCredentials(api_id=api_id, api_hash=raw_hash)

    def get_credentials(self) -> ApiCredentials | None:
        """Load API ID and API Hash from OS vault, encrypted store, or env vars."""
        if vault := self._get_native_vault():
            try:
                if creds := vault.get():
                    return creds
            except Exception:
                # A locked or broken secret service must not stop the app from
                # starting: fall through to the encrypted store and the environment.
                logger.warning("The OS credential vault could not be read; falling back", exc_info=True)
        if creds := self._decrypt_load():
            return creds
        if creds := self._migrate_legacy_plaintext():
            return creds
        return self._from_env()

    def save_credentials(self, creds: ApiCredentials) -> None:
        """Persist API ID and API Hash securely in OS vault or AES-256-GCM store."""
        if vault := self._get_native_vault():
            try:
                vault.set(creds)
                return
            except Exception:
                logger.debug("Native vault write failed, using AES-256-GCM store", exc_info=True)
        self._encrypt_save(creds)

    def clear_credentials(self) -> None:
        """Remove stored credentials from OS vault and encrypted store."""
        if vault := self._get_native_vault():
            vault.clear()
        self._enc_path.unlink(missing_ok=True)
        self._legacy_plain_path.unlink(missing_ok=True)

    def is_first_launch(self) -> bool:
        """Return True if credentials or TDLib database have not been initialized yet."""
        return self.get_credentials() is None or not self.database_dir.exists()


class AnyVault:
    def get(self) -> ApiCredentials | None: ...
    def set(self, creds: ApiCredentials) -> None: ...
    def clear(self) -> None: ...


class _SecretStorageVault(AnyVault):
    def __init__(self, conn: object, collection: object, service_name: str) -> None:
        self._conn = conn
        self._collection = collection
        self._service_name = service_name

    def get(self) -> ApiCredentials | None:
        items = {
            item.get_attributes().get("username"): item.get_secret().decode("utf-8")
            for item in self._collection.search_items({"application": self._service_name})  # type: ignore[attr-defined]
        }
        raw_id = items.get(_KEY_API_ID)
        raw_hash = items.get(_KEY_API_HASH)
        if raw_id and raw_hash:
            return ApiCredentials(api_id=int(raw_id), api_hash=raw_hash.strip())
        return None

    def set(self, creds: ApiCredentials) -> None:
        self._collection.create_item(  # type: ignore[attr-defined]
            f"{self._service_name}:{_KEY_API_ID}",
            {"application": self._service_name, "username": _KEY_API_ID},
            str(creds.api_id).encode("utf-8"),
            replace=True,
        )
        self._collection.create_item(  # type: ignore[attr-defined]
            f"{self._service_name}:{_KEY_API_HASH}",
            {"application": self._service_name, "username": _KEY_API_HASH},
            creds.api_hash.strip().encode("utf-8"),
            replace=True,
        )

    def clear(self) -> None:
        for item in self._collection.search_items({"application": self._service_name}):  # type: ignore[attr-defined]
            item.delete()


class _KeyringVault(AnyVault):
    def __init__(self, keyring_mod: object, service_name: str) -> None:
        self._kr = keyring_mod
        self._service_name = service_name

    def get(self) -> ApiCredentials | None:
        raw_id = self._kr.get_password(self._service_name, _KEY_API_ID)  # type: ignore[attr-defined]
        raw_hash = self._kr.get_password(self._service_name, _KEY_API_HASH)  # type: ignore[attr-defined]
        if raw_id and raw_hash:
            return ApiCredentials(api_id=int(raw_id), api_hash=raw_hash.strip())
        return None

    def set(self, creds: ApiCredentials) -> None:
        self._kr.set_password(self._service_name, _KEY_API_ID, str(creds.api_id))  # type: ignore[attr-defined]
        self._kr.set_password(self._service_name, _KEY_API_HASH, creds.api_hash.strip())  # type: ignore[attr-defined]

    def clear(self) -> None:
        import keyring.errors

        for key in (_KEY_API_ID, _KEY_API_HASH):
            try:
                self._kr.delete_password(self._service_name, key)  # type: ignore[attr-defined]
            except keyring.errors.PasswordDeleteError:
                pass
