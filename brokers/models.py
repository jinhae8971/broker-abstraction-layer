"""
Broker 도메인 모델
==================

모든 broker 구현체가 공통으로 사용하는 데이터 클래스.

설계 원칙:
- frozen=True 로 불변(immutable) 보장 → 동시성 안전
- Decimal 사용 (float 금액 계산 금지)
- 검증 로직은 __post_init__에 집중
- 직렬화는 to_dict() / from_dict() 명시 메서드로 제공
- 증권사 원본 응답은 .raw 필드에 보존 (디버깅용)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Optional


# ============================================================
# Enums
# ============================================================

class OrderSide(str, Enum):
    """매매 구분."""
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    """주문 유형.

    국내주식 한정 호가구분 매핑:
        LIMIT       : 보통(지정가)
        MARKET      : 시장가
        CONDITIONAL : 조건부지정가
        BEST        : 최유리지정가
        PRIMARY     : 최우선지정가
    """
    LIMIT = "limit"
    MARKET = "market"
    CONDITIONAL = "conditional"
    BEST = "best"
    PRIMARY = "primary"


class TimeInForce(str, Enum):
    """주문 유효기간."""
    DAY = "day"   # 당일유효 (기본)
    IOC = "ioc"   # Immediate-Or-Cancel
    FOK = "fok"   # Fill-Or-Kill


class OrderStatus(str, Enum):
    """주문 라이프사이클 상태.

    상태 전이:
        SUBMITTED -> ACCEPTED -> (PARTIALLY_FILLED ->) FILLED
                              -> CANCELLED
                              -> REJECTED
    """
    SUBMITTED = "submitted"              # 클라이언트가 전송, 응답 대기
    ACCEPTED = "accepted"                # 거래소 접수
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"

    @property
    def is_terminal(self) -> bool:
        """더 이상 상태 변경이 발생하지 않는 종결 상태."""
        return self in {
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        }

    @property
    def is_active(self) -> bool:
        """체결 대기 중인 활성 상태."""
        return self in {
            OrderStatus.SUBMITTED,
            OrderStatus.ACCEPTED,
            OrderStatus.PARTIALLY_FILLED,
        }


class Market(str, Enum):
    """거래소 구분."""
    KOSPI = "kospi"
    KOSDAQ = "kosdaq"
    KONEX = "konex"


# ============================================================
# Market Data
# ============================================================

@dataclass(frozen=True, slots=True)
class Quote:
    """현재가 스냅샷."""
    symbol: str
    last: Decimal           # 현재가
    bid: Decimal            # 매수 1호가
    ask: Decimal            # 매도 1호가
    bid_size: int           # 매수 1호가 잔량
    ask_size: int           # 매도 1호가 잔량
    volume: int             # 누적 거래량
    open: Decimal
    high: Decimal
    low: Decimal
    prev_close: Decimal
    timestamp: datetime     # tz-aware (UTC 권장)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Quote.timestamp must be timezone-aware")
        if self.last < 0 or self.bid < 0 or self.ask < 0:
            raise ValueError("Quote prices must be non-negative")

    @property
    def spread(self) -> Decimal:
        """매도-매수 스프레드."""
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal:
        """중간가."""
        return (self.bid + self.ask) / Decimal(2)


@dataclass(frozen=True, slots=True)
class Bar:
    """OHLCV 봉."""
    symbol: str
    timestamp: datetime     # 봉 시작 시각
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    interval: str           # "1m", "5m", "1h", "D", "W", "M"
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Bar.timestamp must be timezone-aware")
        if not (self.low <= self.open <= self.high and
                self.low <= self.close <= self.high):
            raise ValueError(
                f"Bar OHLC invariant violated: "
                f"O={self.open} H={self.high} L={self.low} C={self.close}"
            )


# ============================================================
# Account
# ============================================================

@dataclass(frozen=True, slots=True)
class Balance:
    """계좌 잔고."""
    cash: Decimal                # 예수금
    available_cash: Decimal      # 주문가능금액 (D+0)
    total_equity: Decimal        # 총평가금액 (예수금 + 평가금액)
    buying_power: Decimal        # 매수가능금액 (증거금 반영)
    total_pnl: Decimal           # 총평가손익
    pnl_ratio: Decimal           # 총수익률 (소수: 0.05 = 5%)
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Balance.timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Position:
    """보유 종목 포지션."""
    symbol: str
    quantity: int                # 보유수량 (매도가능 + 매수체결 중 등)
    available_quantity: int      # 매도가능수량
    avg_price: Decimal           # 평균매입단가
    current_price: Decimal       # 현재가
    market_value: Decimal        # 평가금액 = current_price * quantity
    cost_basis: Decimal          # 매입금액 = avg_price * quantity
    unrealized_pnl: Decimal      # 평가손익
    unrealized_pnl_ratio: Decimal  # 수익률
    realized_pnl: Decimal        # 실현손익 (당일/누계 구분은 구현체별)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.quantity < 0:
            raise ValueError("Position.quantity must be non-negative (no short for KR stocks)")
        if self.available_quantity > self.quantity:
            raise ValueError("available_quantity cannot exceed total quantity")


# ============================================================
# Orders
# ============================================================

@dataclass(frozen=True, slots=True)
class OrderRequest:
    """주문 요청 (불변).

    place_order()의 입력. broker_order_id 부여 전 상태.

    client_order_id 규칙:
        - 호출자가 생성하는 멱등성 키
        - 권장 포맷: f"{strategy}-{symbol}-{signal_ts_ms}-{uuid4_short}"
        - 동일 키 재제출 시 IdempotencyGuard가 기존 Order 반환
    """
    client_order_id: str
    symbol: str
    side: OrderSide
    quantity: int
    order_type: OrderType
    price: Optional[Decimal] = None
    time_in_force: TimeInForce = TimeInForce.DAY

    def __post_init__(self) -> None:
        if not self.client_order_id:
            raise ValueError("client_order_id is required for idempotency")
        if self.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        if self.order_type == OrderType.LIMIT and self.price is None:
            raise ValueError("LIMIT order requires price")
        if self.order_type == OrderType.MARKET and self.price is not None:
            # 시장가 주문에 가격이 들어오면 무시되지만, 명시적으로 거부
            raise ValueError("MARKET order must not specify price")
        if self.price is not None and self.price <= 0:
            raise ValueError(f"price must be positive, got {self.price}")


@dataclass(frozen=True, slots=True)
class Order:
    """주문 (불변 스냅샷).

    상태가 변경되면 새로운 Order 인스턴스가 생성된다.
    동일 주문은 broker_order_id로 식별한다.
    """
    broker_order_id: str
    client_order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    time_in_force: TimeInForce
    quantity: int                # 주문수량
    price: Optional[Decimal]     # 지정가 (시장가는 None)
    filled_quantity: int         # 누적 체결수량
    avg_fill_price: Optional[Decimal]  # 평균 체결가
    status: OrderStatus
    submitted_at: datetime
    updated_at: datetime
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.submitted_at.tzinfo is None:
            raise ValueError("Order.submitted_at must be timezone-aware")
        if self.updated_at.tzinfo is None:
            raise ValueError("Order.updated_at must be timezone-aware")
        if self.filled_quantity > self.quantity:
            raise ValueError(
                f"filled_quantity({self.filled_quantity}) > "
                f"quantity({self.quantity})"
            )
        if self.filled_quantity < 0:
            raise ValueError("filled_quantity must be non-negative")

    @property
    def remaining_quantity(self) -> int:
        """미체결 수량."""
        return self.quantity - self.filled_quantity

    @property
    def fill_ratio(self) -> Decimal:
        """체결률 (0.0 ~ 1.0)."""
        if self.quantity == 0:
            return Decimal(0)
        return Decimal(self.filled_quantity) / Decimal(self.quantity)

    @property
    def is_active(self) -> bool:
        return self.status.is_active

    @property
    def is_terminal(self) -> bool:
        return self.status.is_terminal


@dataclass(frozen=True, slots=True)
class Trade:
    """개별 체결 이벤트.

    하나의 Order는 0~N개의 Trade로 체결된다.
    실시간 체결 스트림에서 수신.
    """
    trade_id: str
    broker_order_id: str
    client_order_id: str
    symbol: str
    side: OrderSide
    quantity: int               # 본 체결 수량 (부분 체결 시 일부만)
    price: Decimal              # 본 체결 가격
    commission: Decimal         # 수수료
    tax: Decimal                # 거래세 (매도 시)
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Trade.timestamp must be timezone-aware")
        if self.quantity <= 0:
            raise ValueError("Trade.quantity must be positive")

    @property
    def gross_value(self) -> Decimal:
        """체결 총액 (수수료/세금 제외)."""
        return self.price * Decimal(self.quantity)

    @property
    def net_value(self) -> Decimal:
        """순 체결액 (매수: +수수료, 매도: -수수료-세금)."""
        if self.side == OrderSide.BUY:
            return -(self.gross_value + self.commission)
        return self.gross_value - self.commission - self.tax
