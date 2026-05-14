"""
KIS 인증·토큰 매니저
====================

KIS Developers OAuth2 client_credentials 토큰 발급·갱신.

KIS 토큰 정책:
    - 토큰 유효기간: 24시간
    - 1분당 1회만 발급 가능
    - 만료 전 재발급 시 새 토큰으로 교체됨
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from brokers.exceptions import AuthenticationError, TransportError
from brokers.kis.tr_codes import BASE_URL_MOCK, BASE_URL_PROD, KISEndpoint

logger = logging.getLogger(__name__)


class KISTokenManager:
    """KIS OAuth 토큰 매니저."""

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

    @property
    def app_key(self) -> str:
        return self._app_key

    @property
    def app_secret(self) -> str:
        return self._app_secret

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
        """토큰 발급. KIS는 expires_in을 초 단위로 반환."""
        url = f"{self._base_url}{KISEndpoint.OAUTH_TOKEN.value}"
        try:
            resp = await self._client.post(
                url,
                json={
                    "grant_type": "client_credentials",
                    "appkey": self._app_key,
                    "appsecret": self._app_secret,
                },
                headers={"Content-Type": "application/json"},
            )
        except httpx.TimeoutException as e:
            raise TransportError(f"Token request timeout: {e}") from e
        except httpx.TransportError as e:
            raise TransportError(f"Token request transport: {e}") from e

        if resp.status_code in (401, 403):
            raise AuthenticationError(
                f"Authentication failed: {resp.status_code} {resp.text}",
                broker_code=str(resp.status_code),
                broker_message=resp.text,
            )
        if resp.status_code != 200:
            raise AuthenticationError(
                f"Unexpected token response: {resp.status_code} {resp.text}",
                broker_code=str(resp.status_code),
            )

        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise AuthenticationError(f"Missing access_token: {data}")

        expires_in = data.get("expires_in", 86400)  # 기본 24h
        self._token = token
        self._expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

        logger.info(
            "KIS token issued. mock=%s expires_at=%s",
            self._is_mock,
            self._expires_at,
        )
        return token

    async def get_hashkey(self, body: dict) -> str:
        """주문 요청용 hashkey 발급.

        KIS 주문 API는 본문 변조 방지를 위해 hashkey 헤더가 필요하다.
        """
        token = await self.get_token()
        url = f"{self._base_url}{KISEndpoint.HASHKEY.value}"
        resp = await self._client.post(
            url,
            json=body,
            headers={
                "Content-Type": "application/json",
                "appkey": self._app_key,
                "appsecret": self._app_secret,
                "authorization": f"Bearer {token}",
            },
        )
        if resp.status_code != 200:
            raise AuthenticationError(
                f"hashkey failed: {resp.status_code} {resp.text}"
            )
        return resp.json().get("HASH", "")

    async def revoke(self) -> None:
        async with self._lock:
            if self._token is None:
                return
            url = f"{self._base_url}{KISEndpoint.OAUTH_REVOKE.value}"
            try:
                await self._client.post(
                    url,
                    json={
                        "appkey": self._app_key,
                        "appsecret": self._app_secret,
                        "token": self._token,
                    },
                    headers={"Content-Type": "application/json"},
                )
                logger.info("KIS token revoked")
            except Exception as e:
                logger.warning("KIS token revoke failed (non-fatal): %s", e)
            finally:
                self._token = None
                self._expires_at = None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
