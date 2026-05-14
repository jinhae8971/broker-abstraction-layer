"""
Broker 예외 계층
================

모든 broker 구현체는 본 모듈의 예외만을 raise한다.
증권사 고유 에러 코드는 어댑터 레이어에서 본 예외로 변환되어야 한다.

설계 원칙:
- 호출자가 catch 가능한 명확한 의도별 예외 분리
- 원본 에러 코드/메시지는 .broker_code, .broker_message에 보존
- 재시도 가능 여부는 .retriable 속성으로 노출
"""

from __future__ import annotations

from typing import Optional


class BrokerError(Exception):
    """모든 broker 예외의 루트.

    Attributes:
        message: 사람이 읽을 수 있는 에러 메시지.
        broker_code: 증권사 고유 에러 코드 (예: "9100", "KFOPER0001").
        broker_message: 증권사 원본 에러 메시지.
        retriable: 재시도 가능 여부. 멱등성 보장 위해 호출자가 활용.
    """

    retriable: bool = False

    def __init__(
        self,
        message: str,
        *,
        broker_code: Optional[str] = None,
        broker_message: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.broker_code = broker_code
        self.broker_message = broker_message

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"message={self.message!r}, "
            f"broker_code={self.broker_code!r})"
        )


# ============================================================
# 인증 / 권한
# ============================================================

class AuthenticationError(BrokerError):
    """앱키/시크릿 오류, 토큰 만료, IP 미허용 등."""
    retriable = False


class PermissionDeniedError(BrokerError):
    """알고리즘 계좌 미등록, 종목 거래 권한 없음 등."""
    retriable = False


# ============================================================
# 입력 / 비즈니스 규칙
# ============================================================

class InvalidOrderError(BrokerError):
    """주문 파라미터 검증 실패 (수량 0, 호가 단위 위반 등)."""
    retriable = False


class InsufficientFundsError(BrokerError):
    """주문가능금액·수량 부족."""
    retriable = False


class SymbolNotFoundError(BrokerError):
    """존재하지 않거나 거래 불가 종목."""
    retriable = False


class OrderNotFoundError(BrokerError):
    """존재하지 않는 주문번호 조회/정정/취소."""
    retriable = False


class MarketClosedError(BrokerError):
    """장 마감 상태에서 주문 시도."""
    retriable = False


# ============================================================
# 네트워크 / 인프라
# ============================================================

class TransportError(BrokerError):
    """네트워크 단절, 타임아웃, 5xx 등 일시 장애."""
    retriable = True


class RateLimitError(BrokerError):
    """API 호출 한도 초과.

    Attributes:
        retry_after: 재시도 대기 시간(초). 응답 헤더 기반 권장값.
    """
    retriable = True

    def __init__(
        self,
        message: str,
        *,
        retry_after: Optional[float] = None,
        broker_code: Optional[str] = None,
        broker_message: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            broker_code=broker_code,
            broker_message=broker_message,
        )
        self.retry_after = retry_after


# ============================================================
# 상태 / 동시성
# ============================================================

class OrderRejectedError(BrokerError):
    """거래소가 주문을 거부한 경우 (조건 미달, 가격제한폭 초과 등)."""
    retriable = False


class DuplicateOrderError(BrokerError):
    """동일 client_order_id로 이미 제출된 주문이 존재."""
    retriable = False
