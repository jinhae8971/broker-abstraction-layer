"""
키움 예외 계층
==============

키움 API의 return_code를 일관된 예외로 매핑한다.

설계:
    - 모든 예외는 KiwoomError를 상속
    - retriable 플래그로 재시도 가능 여부 명시
    - broker_code, broker_message로 원본 보존
"""

from __future__ import annotations

from typing import Optional


class KiwoomError(Exception):
    """모든 키움 어댑터 예외의 베이스."""

    retriable: bool = False
    """transient한 에러로 재시도가 합리적인지."""

    def __init__(
        self,
        message: str,
        *,
        broker_code: Optional[str] = None,
        broker_message: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.broker_code = broker_code
        self.broker_message = broker_message
        self.retry_after = retry_after  # 초 단위 권장 대기

    def __repr__(self) -> str:
        parts = [self.__class__.__name__, f"message={self.args[0]!r}"]
        if self.broker_code:
            parts.append(f"code={self.broker_code!r}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"<{' '.join(parts)}>"


# ============================================================
# 인증·권한
# ============================================================

class AuthenticationError(KiwoomError):
    """토큰 발급 실패, 자격 증명 오류, IP 미허용."""
    retriable = False


class PermissionDeniedError(KiwoomError):
    """알고리즘 계좌 미등록, 권한 부족."""
    retriable = False


# ============================================================
# 시세
# ============================================================

class SymbolNotFoundError(KiwoomError):
    """존재하지 않거나 거래 불가 종목."""
    retriable = False


# ============================================================
# 주문
# ============================================================

class InvalidOrderError(KiwoomError):
    """주문 파라미터 오류 (가격 단위·수량·호가구분 불일치 등)."""
    retriable = False


class InsufficientFundsError(KiwoomError):
    """주문가능금액·주문가능수량 부족."""
    retriable = False


class OrderRejectedError(KiwoomError):
    """거래소·증권사에 의한 명시적 거부."""
    retriable = False


class OrderNotFoundError(KiwoomError):
    """존재하지 않는 broker_order_id 조회 시도."""
    retriable = False

    def __init__(self, broker_order_id: str) -> None:
        super().__init__(
            f"order not found: {broker_order_id}",
            broker_code="NOT_FOUND",
        )
        self.broker_order_id = broker_order_id


class MarketClosedError(KiwoomError):
    """장 시간 외 주문 거부."""
    retriable = False


# ============================================================
# 전송·서버
# ============================================================

class TransportError(KiwoomError):
    """네트워크 장애, 타임아웃, 5xx."""
    retriable = True


class RateLimitError(KiwoomError):
    """초당·일별 호출 한도 초과."""
    retriable = True
