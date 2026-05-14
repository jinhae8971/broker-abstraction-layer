"""
KIS REST 클라이언트
===================

KIS는 키움과 달리 다음이 특징:
    - tr_id 헤더로 TR 구분 (실전/모의 구분도 tr_id 첫글자로)
    - 주문 시 hashkey 헤더 필수
    - rt_cd 필드로 응답 성공 판정 ('0'=성공)
    - 모의투자는 초당 2건, 실전은 초당 20건
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

import httpx

from brokers.exceptions import (
    AuthenticationError,
    BrokerError,
    InsufficientFundsError,
    InvalidOrderError,
    OrderRejectedError,
    RateLimitError,
    TransportError,
)
from brokers.kis.auth import KISTokenManager
from brokers.kis.tr_codes import (
    KISEndpoint,
    RATE_LIMIT_MOCK,
    RATE_LIMIT_PROD,
)

logger = logging.getLogger(__name__)


class KISTokenBucket:
    """KIS 전용 Token Bucket (키움 구현과 동일 로직)."""

    def __init__(self, rate_per_sec: int) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        self._capacity = float(rate_per_sec)
        self._rate = float(rate_per_sec)
        self._tokens = float(rate_per_sec)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last
            self._tokens = min(
                self._capacity, self._tokens + elapsed * self._rate
            )
            self._last = now
            if self._tokens >= 1:
                self._tokens -= 1
                return
            wait_seconds = (1.0 - self._tokens) / self._rate
        await asyncio.sleep(wait_seconds)
        async with self._lock:
            self._tokens = 0.0
            self._last = time.monotonic()


# ============================================================
# KIS msg_cd → 예외 매핑 (대표 사례)
# ============================================================

_ERROR_MSG_CD_MAP: dict[str, type[BrokerError]] = {
    # 인증 관련
    "OAUTH-001": AuthenticationError,
    "OPSP0007": AuthenticationError,
    # 주문 관련 (실제 msg_cd는 KIS 가이드 참조)
    "APBK0918": InsufficientFundsError,
    "APBK1620": InvalidOrderError,
    "APBK0545": OrderRejectedError,
}


def _map_kis_error(msg_cd: str, msg: str) -> BrokerError:
    exc_cls = _ERROR_MSG_CD_MAP.get(msg_cd, BrokerError)
    return exc_cls(
        f"[{msg_cd}] {msg}",
        broker_code=msg_cd,
        broker_message=msg,
    )


class KISRestClient:
    """KIS REST API 호출 클라이언트."""

    def __init__(
        self,
        token_mgr: KISTokenManager,
        *,
        rate_limit: Optional[int] = None,
        max_retries: int = 3,
        timeout: float = 10.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._token_mgr = token_mgr
        rate = rate_limit or (
            RATE_LIMIT_MOCK if token_mgr.is_mock else RATE_LIMIT_PROD
        )
        self._bucket = KISTokenBucket(rate)
        self._max_retries = max_retries

        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=token_mgr.base_url,
            timeout=httpx.Timeout(timeout, connect=5.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get(
        self,
        endpoint: KISEndpoint,
        tr_id: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """KIS는 조회는 GET, 주문은 POST."""
        return await self._request(
            "GET", endpoint.value, tr_id, params=params,
        )

    async def post(
        self,
        endpoint: KISEndpoint,
        tr_id: str,
        body: dict[str, Any],
        *,
        require_hashkey: bool = True,
    ) -> dict[str, Any]:
        """주문류 호출. hashkey 자동 발급."""
        return await self._request(
            "POST", endpoint.value, tr_id, body=body,
            require_hashkey=require_hashkey,
        )

    async def _request(
        self,
        method: str,
        path: str,
        tr_id: str,
        *,
        params: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        require_hashkey: bool = False,
    ) -> dict[str, Any]:
        attempt = 0
        last_exc: Optional[Exception] = None

        while attempt <= self._max_retries:
            await self._bucket.acquire()
            try:
                token = await self._token_mgr.get_token()
                headers = {
                    "Content-Type": "application/json; charset=UTF-8",
                    "authorization": f"Bearer {token}",
                    "appkey": self._token_mgr.app_key,
                    "appsecret": self._token_mgr.app_secret,
                    "tr_id": tr_id,
                    "custtype": "P",  # 개인
                }
                if require_hashkey and body:
                    headers["hashkey"] = await self._token_mgr.get_hashkey(body)

                resp = await self._client.request(
                    method, path,
                    params=params,
                    json=body if body else None,
                    headers=headers,
                )
            except httpx.TimeoutException as e:
                last_exc = TransportError(f"Timeout: {e}")
                attempt += 1
                await self._backoff(attempt)
                continue
            except httpx.TransportError as e:
                last_exc = TransportError(f"Transport: {e}")
                attempt += 1
                await self._backoff(attempt)
                continue

            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "1"))
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(retry_after)
                    continue
                raise RateLimitError(
                    "Rate limit exceeded",
                    retry_after=retry_after,
                )
            if resp.status_code in (401, 403):
                raise AuthenticationError(
                    f"HTTP {resp.status_code}: {resp.text}",
                    broker_code=str(resp.status_code),
                )
            if resp.status_code >= 500:
                last_exc = TransportError(
                    f"HTTP {resp.status_code}: {resp.text}",
                )
                attempt += 1
                await self._backoff(attempt)
                continue
            if resp.status_code != 200:
                raise BrokerError(
                    f"Unexpected HTTP {resp.status_code}: {resp.text}",
                )

            data = resp.json()
            rt_cd = str(data.get("rt_cd", "0"))
            msg_cd = str(data.get("msg_cd", ""))
            msg = str(data.get("msg1", ""))

            if rt_cd != "0":
                raise _map_kis_error(msg_cd, msg)
            return data

        if last_exc:
            raise last_exc
        raise BrokerError("Request failed without explicit error")

    async def _backoff(self, attempt: int) -> None:
        wait = min(0.5 * (2 ** (attempt - 1)), 8.0)
        logger.debug("KIS retry backoff %.2fs (attempt=%d)", wait, attempt)
        await asyncio.sleep(wait)
