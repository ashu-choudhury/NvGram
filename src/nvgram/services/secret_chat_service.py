"""End-to-end encrypted Secret Chats service backed by TDLib."""

from __future__ import annotations

from typing import Any

from nvgram.core.tdlib_gateway import TDLibGateway


class SecretChatService:
    """Manages TDLib E2EE secret chat creation, closing, TTL, and key verification."""

    def __init__(self, gateway: TDLibGateway) -> None:
        self._gateway = gateway

    async def create_secret_chat(self, user_id: int) -> dict[str, Any]:
        return await self._gateway.request(
            {"@type": "createNewSecretChat", "user_id": user_id}
        )

    async def close_secret_chat(self, secret_chat_id: int) -> None:
        await self._gateway.request(
            {"@type": "closeSecretChat", "secret_chat_id": secret_chat_id}
        )

    async def set_auto_delete_time(self, chat_id: int, ttl_seconds: int) -> None:
        await self._gateway.request(
            {
                "@type": "setChatMessageAutoDeleteTime",
                "chat_id": chat_id,
                "message_auto_delete_time": ttl_seconds,
            }
        )

    @staticmethod
    def format_key_fingerprint(key_hash_hex: str) -> str:
        """Format a secret chat key hash into readable 4-char groups for screen readers."""
        clean = key_hash_hex.replace(" ", "").upper()
        return " ".join(clean[i : i + 4] for i in range(0, len(clean), 4))
