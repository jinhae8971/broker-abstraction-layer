"""
키움 REST 클라이언트
====================

키움 REST API 호출 공통 레이어.

기능:
    - Token Bucket Rate Limiter (초당 제한)
    - 지수 백오프 재시도 (transient error)
    - 응답 return_code 자동 체크
    - 키움 에러 코드 → brokers.exceptions 매핑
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
    MarketClosedError,
    OrderNotFoundError,
    OrderRejectedError,
    PermissionDeniedError,
    RateLimitError,
    SymbolNotFoundError,
    TransportError,
)
from brokers.kiwoom.auth import KiwoomTokenManager
from brokers.kiwoom.tr_codes import RATE_LIMIT_PER_SECOND, KiwoomApiId, KiwoomEndpoint

logger = logging.getLogger(__name__)


class TokenBucket:
    """비동기 Token Bucket Rate Limiter.

    초당 N건 호출 제한을 강제한다. 한도 초과 시 await으로 대기.
    """

    def __init__(self, rate_per_sec: int = RATE_LIMIT_PER_SECOND) -> None:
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
        # lock 밖에서 sleep (다른 acquire가 기다리지 않도록)
        await asyncio.sleep(wait_seconds)
        async with self._lock:
            self._tokens = 0.0
            self._last = time.monotonic()


# ============================================================
# 키움 에러 코드 → 예외 매핑
# ============================================================
# 키움 가이드에 명시된 주요 에러 코드. 실제 코드는 가이드 확인 후 보강.

_ERROR_CODE_MAP: dict[str, type[BrokerError]] = {
    # 인증
    "9100": AuthenticationError,
    "9101": AuthenticationError,
    "9102": PermissionDeniedError,
    # 시세
    "9200": SymbolNotFoundError,
    # 주문
    "9300": InvalidOrderError,
    "9301": InsufficientFundsError,
    "9302": MarketClosedError,
    "9303": OrderNotFoundError,
    "9304": OrderRejectedError,
    # Rate Limit
    "9999": RateLimitError,
}


def _map_error(
    return_code: str, return_msg: str
) -> BrokerError:
    """키움 return_code → broker exception."""
    exc_cls = _ERROR_CODE_MAP.get(return_code, BrokerError)
    return exc_cls(
        f"[{return_code}] {return_msg}",
        broker_code=return_code,
        broker_message=return_msg,
    )


# ============================================================
# REST Client
# ============================================================

class KiwoomRestClient:
    """키움 REST API 호출 클라이언트.

    Args:
        token_mgr: 토큰 매니저.
        rate_limit: 초당 호출 한도.
        max_retries: transient error 재시도 횟수.
        timeout: 요청 타임아웃 (초).
        http_client: 외부 주입 가능 (테스트용).
    """

    def __init__(
        self,
        token_mgr: KiwoomTokenManager,
        *,
        rate_limit: int = RATE_LIMIT_PER_SECOND,
        max_retries: int = 3,
        timeout: float = 10.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._token_mgr = token_mgr
        self._bucket = TokenBucket(rate_limit)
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

    async def request(
        self,
        endpoint: KiwoomEndpoint,
        api_id: KiwoomApiId,
        body: Optional[dict[str, Any]] = None,
        *,
        method: str = "POST",
        cont_yn: str = "N",
        next_key: str = "",
    ) -> dict[str, Any]:
        """키움 API 호출.

        Args:
            endpoint: API 경로.
            api_id: TR ID (헤더 'api-id'에 들어감).
            body: 요청 본문.
            method: HTTP 메서드.
            cont_yn: 연속조회 여부 ('Y'/'N').
            next_key: 연속조회 키.

        Returns:
            응답 JSON (dict).

        Raises:
            BrokerError 계열.
        """
        attempt = 0
        last_exc: Optional[Exception] = None

        while attempt <= self._max_retries:
            await self._bucket.acquire()
            try:
                token = await self._token_mgr.get_token()
                headers = {
                    "Content-Type": "application/json;charset=UTF-8",
                    "authorization": f"Bearer {token}",
                    "cont-yn": cont_yn,
                    "next-key": next_key,
                    "api-id": api_id.value,
                }
                resp = await self._client.request(
                    method,
                    endpoint.value,
                    json=body or {},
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

            # HTTP 레벨 에러
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "1"))
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(retry_after)
                    continue
                raise RateLimitError(
                    "Rate limit exceeded after retries",
                    retry_after=retry_after,
                    broker_code="429",
                )
            if resp.status_code in (401, 403):
                raise AuthenticationError(
                    f"HTTP {resp.status_code}: {resp.text}",
                    broker_code=str(resp.status_code),
                )
            if resp.status_code >= 500:
                last_exc = TransportError(
                    f"HTTP {resp.status_code}: {resp.text}",
                    broker_code=str(resp.status_code),
                )
                attempt += 1
                await self._backoff(attempt)
                continue
            if resp.status_code != 200:
                raise BrokerError(
                    f"Unexpected HTTP {resp.status_code}: {resp.text}",
                    broker_code=str(resp.status_code),
                )

            data = resp.json()
            return_code = str(data.get("return_code", "0"))
            return_msg = data.get("return_msg", "")

            if return_code != "0":
                raise _map_error(return_code, return_msg)
            return data

        # 재시도 소진
        if last_exc:
            raise last_exc
        raise BrokerError("Request failed without explicit error")

    async def _backoff(self, attempt: int) -> None:
        """지수 백오프. 1차 0.5s, 2차 1.0s, 3차 2.0s..."""
        wait = min(0.5 * (2 ** (attempt - 1)), 8.0)
        logger.debug("Retry backoff %.2fs (attempt=%d)", wait, attempt)
        await asyncio.sleep(wait)
