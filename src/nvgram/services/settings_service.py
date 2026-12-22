"""Full Telegram settings (privacy, sessions, notifications, storage, proxy) & app prefs."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import msgspec

from nvgram.core.tdlib_gateway import TDLibGateway

logger = logging.getLogger(__name__)


class AppPreferences(msgspec.Struct):
    """Local accessibility and UI preferences persisted as JSON."""

    check_updates: bool = False
    quiet_until: int = 0
    private_previews: bool = False
    ctrl_enter: bool = False
    zoom: int = 0
    favorites: dict[str, list[int]] = msgspec.field(default_factory=dict)
    templates: dict[str, list[str]] = msgspec.field(default_factory=dict)
    reminders: dict[str, list[tuple[int, int, int]]] = msgspec.field(default_factory=dict)
    starred: dict[str, list[tuple[int, int]]] = msgspec.field(default_factory=dict)
    mic_noise_level: int = 2
    speaker_noise_level: int = 1
    speech_enabled: bool = True
    earcons_enabled: bool = True
    announce_incoming_messages: bool = True
    announce_typing: bool = False
    run_in_background: bool = True
    language_code: str = "en"
    # Per chat: [message id, pixel offset] of where the user was reading.
    chat_anchors: dict[str, list[int]] = msgspec.field(default_factory=dict)


class SettingsService:
    """Manages both Telegram account settings (TDLib) and local app preferences."""

    def __init__(self, gateway: TDLibGateway, data_dir: Path) -> None:
        self._gateway = gateway
        self._prefs_path = data_dir / "preferences.json"
        self.prefs = self._load_prefs()

    def _load_prefs(self) -> AppPreferences:
        if not self._prefs_path.exists():
            return AppPreferences()
        try:
            return msgspec.json.decode(self._prefs_path.read_bytes(), type=AppPreferences)
        except Exception:
            # Falling back to defaults is right, but the file also holds starred
            # messages, reminders, templates and favourites. Overwriting it with
            # defaults on the next save would destroy them, so keep a copy.
            backup = self._prefs_path.with_name(
                f"{self._prefs_path.name}.unreadable-{int(time.time())}"
            )
            try:
                self._prefs_path.replace(backup)
                logger.warning(
                    "preferences.json could not be read; the old file is kept at %s", backup
                )
            except OSError:
                logger.warning("preferences.json could not be read or backed up", exc_info=True)
            return AppPreferences()

    def save_prefs(self) -> None:
        self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
        from tempfile import NamedTemporaryFile

        with NamedTemporaryFile(dir=self._prefs_path.parent, delete=False) as tmp:
            path = Path(tmp.name)
            try:
                tmp.write(msgspec.json.encode(self.prefs))
                tmp.close()
                path.replace(self._prefs_path)
            finally:
                path.unlink(missing_ok=True)

    def stars(self, account: int) -> list[tuple[int, int]]:
        return list(self.prefs.starred.get(str(account), []))

    def set_star(self, account: int, target: tuple[int, int], enabled: bool) -> None:
        if account <= 0 or not target[0] or target[1] <= 0:
            raise ValueError("Invalid message reference")
        old = self.prefs.starred
        rows = [row for row in self.stars(account) if row != target]
        if enabled:
            rows.insert(0, target)
        self.prefs.starred = {**old, str(account): rows}
        try:
            self.save_prefs()
        except OSError:
            self.prefs.starred = old
            raise

    # --- Privacy & Security ---

    async def get_privacy_rules(self, setting_type: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "getUserPrivacySettingRules",
                "setting": {"@type": setting_type},
            }
        )

    async def set_privacy_rules(self, setting_type: str, rules: list[dict[str, Any]]) -> None:
        await self._gateway.request(
            {
                "@type": "setUserPrivacySettingRules",
                "setting": {"@type": setting_type},
                "rules": {"@type": "userPrivacySettingRules", "rules": rules},
            }
        )

    async def get_active_sessions(self) -> list[dict[str, Any]]:
        res = await self._gateway.request({"@type": "getActiveSessions"})
        return list(res.get("sessions", []))

    async def terminate_session(self, session_id: int) -> None:
        await self._gateway.request({"@type": "terminateSession", "session_id": session_id})

    async def terminate_other_sessions(self) -> None:
        await self._gateway.request({"@type": "terminateAllOtherSessions"})

    # --- Notifications ---

    async def get_scope_notifications(self, scope_type: str) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "getScopeNotificationSettings",
                "scope": {"@type": scope_type},
            }
        )

    async def set_scope_notifications(
        self,
        scope_type: str,
        mute_for: int,
        show_preview: bool = True,
    ) -> None:
        await self._gateway.request(
            {
                "@type": "setScopeNotificationSettings",
                "scope": {"@type": scope_type},
                "notification_settings": {
                    "@type": "scopeNotificationSettings",
                    "mute_for": mute_for,
                    "show_preview": show_preview,
                },
            }
        )

    # --- Storage & Proxies ---

    async def get_storage_statistics(self) -> dict[str, Any]:
        return await self._gateway.request({"@type": "getStorageStatistics", "chat_limit": 20})

    async def optimize_storage(self, ttl_seconds: int = 604800) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "optimizeStorage",
                "size": 0,
                "ttl": ttl_seconds,
                "count": 0,
                "immunity_delay": 0,
                "file_types": [],
                "chat_ids": [],
                "exclude_chat_ids": [],
                "return_deleted_file_statistics": False,
                "chat_limit": 0,
            }
        )

    async def get_proxies(self) -> list[dict[str, Any]]:
        res = await self._gateway.request({"@type": "getProxies"})
        return list(res.get("proxies", []))

    async def add_socks5_proxy(
        self,
        server: str,
        port: int,
        username: str = "",
        password: str = "",
        enable: bool = True,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "addProxy",
                "proxy": {
                    "@type": "proxy",
                    "server": server,
                    "port": port,
                    "type": {
                        "@type": "proxyTypeSocks5",
                        "username": username,
                        "password": password,
                    },
                },
                "enable": enable,
                "comment": "",
            }
        )

    async def add_http_proxy(
        self,
        server: str,
        port: int,
        username: str = "",
        password: str = "",
        enable: bool = True,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "addProxy",
                "proxy": {
                    "@type": "proxy",
                    "server": server,
                    "port": port,
                    "type": {
                        "@type": "proxyTypeHttp",
                        "username": username,
                        "password": password,
                        "http_only": False,
                    },
                },
                "enable": enable,
                "comment": "",
            }
        )

    async def add_mtproto_proxy(
        self,
        server: str,
        port: int,
        secret: str,
        enable: bool = True,
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "addProxy",
                "proxy": {
                    "@type": "proxy",
                    "server": server,
                    "port": port,
                    "type": {"@type": "proxyTypeMtproto", "secret": secret},
                },
                "enable": enable,
                "comment": "",
            }
        )

    async def toggle_proxy(self, proxy_id: int, enable: bool) -> None:
        if enable:
            await self._gateway.request({"@type": "enableProxy", "proxy_id": proxy_id})
        else:
            await self._gateway.request({"@type": "disableProxy"})

    async def remove_proxy(self, proxy_id: int) -> None:
        await self._gateway.request({"@type": "removeProxy", "proxy_id": proxy_id})

    async def ping_proxy(self, proxy_id: int) -> dict[str, Any]:
        """Ping one saved proxy. TDLib wants the proxy object, not its id."""
        for proxy in await self.get_proxies():
            if int(proxy.get("id", 0)) == int(proxy_id):
                return await self._gateway.request({"@type": "pingProxy", "proxy": proxy})
        raise ValueError(f"Unknown proxy id {proxy_id}")

    # --- Own Profile, Blocked Users & 2FA ---

    async def get_me(self) -> dict[str, Any]:
        return await self._gateway.request({"@type": "getMe"})

    async def update_profile(
        self, first_name: str, last_name: str = "", bio: str | None = None
    ) -> None:
        await self._gateway.request(
            {
                "@type": "setName",
                "first_name": first_name.strip(),
                "last_name": last_name.strip(),
            }
        )
        if bio is not None:
            await self._gateway.request({"@type": "setBio", "bio": bio.strip()})

    async def set_username(self, username: str) -> None:
        await self._gateway.request(
            {"@type": "setUsername", "username": username.strip().lstrip("@")}
        )

    async def set_profile_photo(self, file_path: str) -> None:
        await self._gateway.request(
            {
                "@type": "setProfilePhoto",
                "photo": {
                    "@type": "inputChatPhotoStatic",
                    "photo": {"@type": "inputFileLocal", "path": file_path},
                },
                "is_public": True,
            }
        )

    async def get_blocked_users(self, offset: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        res = await self._gateway.request(
            {
                "@type": "getBlockedMessageSenders",
                "block_list": {"@type": "blockListMain"},
                "offset": offset,
                "limit": limit,
            }
        )
        return list(res.get("senders", []))

    async def set_2fa_password(
        self, old_password: str, new_password: str, hint: str = ""
    ) -> dict[str, Any]:
        return await self._gateway.request(
            {
                "@type": "setPassword",
                "old_password": old_password,
                "new_password": new_password,
                "new_hint": hint,
                "set_recovery_email_address": False,
                "new_recovery_email_address": "",
            }
        )
