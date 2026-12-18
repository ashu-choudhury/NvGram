"""Dedicated authentication state machine driven by TDLib authorization updates."""

from __future__ import annotations

import platform
from typing import Any

from nvgram.core.credentials import ApiCredentials, CredentialStore
from nvgram.core.event_bus import EventBus
from nvgram.core.events import (
    AuthErrorEvent,
    AuthStage,
    AuthStateChanged,
    TDLibUpdateEvent,
)
from nvgram.core.tdlib_gateway import TDLibError, TDLibGateway


class AuthService:
    """Manages TDLib's full login, OTP, 2FA, QR, and logout lifecycle."""

    def __init__(
        self,
        gateway: TDLibGateway,
        bus: EventBus,
        credentials: CredentialStore,
    ) -> None:
        self._gateway = gateway
        self._bus = bus
        self._credentials = credentials
        self._stage = AuthStage.INITIALIZING
        self._waiting_for_params = False
        self._unsub = self._bus.subscribe(TDLibUpdateEvent, self._on_tdlib_update, weak=False)

    @property
    def stage(self) -> AuthStage:
        return self._stage

    def close(self) -> None:
        self._unsub()

    async def _on_tdlib_update(self, event: TDLibUpdateEvent) -> None:
        if event.update_type != "updateAuthorizationState":
            return
        auth_state = event.data.get("authorization_state", {})
        await self._handle_auth_state(auth_state)

    async def _handle_auth_state(self, auth_state: dict[str, Any]) -> None:
        match auth_state.get("@type"):
            case "authorizationStateWaitTdlibParameters":
                self._waiting_for_params = True
                creds = self._credentials.get_credentials()
                if creds is None:
                    await self._transition(AuthStage.NEED_CREDENTIALS)
                else:
                    await self._send_tdlib_parameters(creds)

            case "authorizationStateWaitPhoneNumber":
                self._waiting_for_params = False
                await self._transition(AuthStage.WAIT_PHONE_NUMBER)

            case "authorizationStateWaitCode":
                code_info = auth_state.get("code_info", {})
                code_type = str(code_info.get("type", {}).get("@type", ""))
                await self._transition(AuthStage.WAIT_CODE, code_type=code_type)

            case "authorizationStateWaitPassword":
                hint = str(auth_state.get("password_hint", ""))
                await self._transition(AuthStage.WAIT_PASSWORD, hint=hint)

            case "authorizationStateWaitOtherDeviceConfirmation":
                link = str(auth_state.get("link", ""))
                await self._transition(AuthStage.WAIT_QR_CONFIRMATION, qr_link=link)

            case "authorizationStateReady":
                await self._transition(AuthStage.READY)

            case "authorizationStateLoggingOut":
                await self._transition(AuthStage.LOGGING_OUT)

            case "authorizationStateClosed":
                await self._transition(AuthStage.CLOSED)

    async def _transition(
        self,
        stage: AuthStage,
        *,
        hint: str = "",
        code_type: str = "",
        qr_link: str = "",
    ) -> None:
        import logging

        logging.getLogger(__name__).info("AuthService transition -> %s", stage.value)
        self._stage = stage
        await self._bus.publish(
            AuthStateChanged(stage=stage, hint=hint, code_type=code_type, qr_link=qr_link)
        )

    async def submit_credentials(self, api_id: int, api_hash: str) -> None:
        """Save API credentials in OS keyring and configure TDLib."""
        creds = ApiCredentials(api_id=api_id, api_hash=api_hash.strip())
        self._credentials.save_credentials(creds)
        if self._waiting_for_params:
            await self._send_tdlib_parameters(creds)

    async def _send_tdlib_parameters(self, creds: ApiCredentials) -> None:
        self._credentials.ensure_directories()
        try:
            await self._gateway.request(
                {
                    "@type": "setTdlibParameters",
                    "use_test_dc": False,
                    "database_directory": str(self._credentials.database_dir),
                    "files_directory": str(self._credentials.files_dir),
                    "database_encryption_key": "",
                    "use_file_database": True,
                    "use_chat_info_database": True,
                    "use_message_database": True,
                    "use_secret_chats": True,
                    "api_id": creds.api_id,
                    "api_hash": creds.api_hash,
                    "system_language_code": "en",
                    "device_model": f"NVGram ({platform.system()})",
                    "system_version": platform.release(),
                    "application_version": "0.1.0",
                }
            )
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))

    async def submit_phone(self, phone_number: str) -> None:
        """Send user's phone number to Telegram to trigger OTP."""
        try:
            await self._gateway.request(
                {
                    "@type": "setAuthenticationPhoneNumber",
                    "phone_number": phone_number.strip(),
                }
            )
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))

    async def submit_code(self, code: str) -> None:
        """Submit the OTP verification code."""
        try:
            await self._gateway.request(
                {
                    "@type": "checkAuthenticationCode",
                    "code": code.strip(),
                }
            )
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))

    async def submit_password(self, password: str) -> None:
        """Submit 2FA cloud password."""
        try:
            await self._gateway.request(
                {
                    "@type": "checkAuthenticationPassword",
                    "password": password,
                }
            )
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))

    async def request_qr_login(self) -> None:
        """Switch to QR code authentication."""
        try:
            await self._gateway.request(
                {"@type": "requestQrCodeAuthentication", "other_user_ids": []}
            )
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))

    async def cancel_qr_login(self) -> None:
        """Return from QR login to phone number entry."""
        if self._stage == AuthStage.WAIT_QR_CONFIRMATION:
            await self._transition(AuthStage.WAIT_PHONE_NUMBER)

    async def logout(self) -> None:
        """Log out from the current Telegram session."""
        try:
            await self._gateway.request({"@type": "logOut"})
        except TDLibError as err:
            await self._bus.publish(AuthErrorEvent(code=err.code, message=err.message))
