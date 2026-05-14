"""
키움 OAuth 토큰 매니저
======================

키움 OpenAPI client_credentials 방식 토큰 발급·갱신.

특징:
    - asyncio.Lock으로 동시 갱신 방지
    - 만료 5분 전 사전 갱신
    - 실패 시 AuthenticationError raise
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from kiwoom.codes import BASE_URL_MOCK, BASE_URL_PROD, Endpoint
from kiwoom.exceptions import AuthenticationError, TransportError

logger = logging.getLogger(__name__)


class TokenManager:
    """키움 OAuth 토큰 발급·갱신 매니저.

    Args:
        app_key: 키움 App Key.
        app_secret: 키움 Secret Key.
        is_mock: True면 모의투자 환경.
        refresh_margin_seconds: 만료 N초 전 갱신 (기본 300).
        http_client: 외부 주입 (테스트용).
    """

    TOKEN_EXPIRES_DT_FORMAT = "%Y%m%d%H%M%S"

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        *,
        is_mock: bool = False,
        refresh_margin_seconds: int = 300,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        if not app_key or not app_secret:
            raise ValueError("app_key and app_secret are required")

        self._app_key = app_key
        self._app_secret = app_secret
        self._is_mock = is_mock
        self._refresh_margin = timedelta(seconds=refresh_margin_seconds)
        self._base_url = BASE_URL_MOCK if is_mock else BASE_URL_PROD

        self._token: Optional[str] = None
        self._expires_at: Optional[datetime] = None
        self._lock = asyncio.Lock()

        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=10.0)

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def is_mock(self) -> bool:
        return self._is_mock

    def is_valid(self) -> bool:
        if self._token is None or self._expires_at is None:
            return False
        return datetime.now(timezone.utc) < self._expires_at - self._refresh_margin

    async def get_token(self) -> str:
        async with self._lock:
            if self.is_valid():
                return self._token  # type: ignore[return-value]
            return await self._issue_token()

    async def _issue_token(self) -> str:
        url = f"{self._base_url}{Endpoint.OAUTH_TOKEN.value}"
        try:
            resp = await self._client.post(
                url,
                json={
                    "grant_type": "client_credentials",
                    "appkey": self._app_key,
                    "secretkey": self._app_secret,
                },
                headers={"Content-Type": "application/json;charset=UTF-8"},
            )
        except httpx.TimeoutException as e:
            raise TransportError(f"Token request timeout: {e}") from e
        except httpx.TransportError as e:
            raise TransportError(f"Token transport error: {e}") from e

        if resp.status_code in (401, 403):
            raise AuthenticationError(
                f"Authentication failed: {resp.status_code} {resp.text}",
                broker_code=str(resp.status_code),
                broker_message=resp.text,
            )
        if resp.status_code >= 500:
            raise TransportError(
                f"Server error during token issue: {resp.status_code}",
                broker_code=str(resp.status_code),
            )
        if resp.status_code != 200:
            raise AuthenticationError(
                f"Unexpected token response: {resp.status_code} {resp.text}",
                broker_code=str(resp.status_code),
            )

        data = resp.json()
        if data.get("return_code", 0) != 0:
            raise AuthenticationError(
                data.get("return_msg", "Token issue failed"),
                broker_code=str(data.get("return_code")),
                broker_message=data.get("return_msg"),
            )

        token = data.get("token") or data.get("access_token")
        expires_dt = data.get("expires_dt") or data.get("token_expired")

        if not token:
            raise AuthenticationError(f"Token field missing in response: {data}")

        self._token = token
        if expires_dt:
            try:
                naive = datetime.strptime(expires_dt, self.TOKEN_EXPIRES_DT_FORMAT)
                # 키움 응답은 KST. UTC로 보정.
                self._expires_at = (naive - timedelta(hours=9)).replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                logger.warning(
                    "Unexpected expires_dt format %r, defaulting to 1h",
                    expires_dt,
                )
                self._expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        else:
            self._expires_at = datetime.now(timezone.utc) + timedelta(hours=23)

        logger.info(
            "Kiwoom token issued. mock=%s expires_at=%s",
            self._is_mock,
            self._expires_at,
        )
        return token

    async def revoke(self) -> None:
        async with self._lock:
            if self._token is None:
                return
            url = f"{self._base_url}{Endpoint.OAUTH_REVOKE.value}"
            try:
                await self._client.post(
                    url,
                    json={
                        "appkey": self._app_key,
                        "secretkey": self._app_secret,
                        "token": self._token,
                    },
                    headers={"Content-Type": "application/json;charset=UTF-8"},
                )
                logger.info("Kiwoom token revoked")
            except Exception as e:
                logger.warning("Token revoke failed (non-fatal): %s", e)
            finally:
                self._token = None
                self._expires_at = None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
