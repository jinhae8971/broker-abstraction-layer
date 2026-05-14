"""
키움 자동매매 도메인 모델
=========================

모든 모델은 frozen=True, slots=True dataclass로 정의되어
- 의도치 않은 변경 차단
- 메모리·해시 효율
- Decimal 금액·tz-aware datetime 강제

설계 원칙:
    1. 외부 응답을 본 모델로 정규화한 뒤 전략 레이어가 사용한다.
    2. 원본 응답은 ``raw`` 필드에 보존하여 디버깅·재처리 가능.
    3. 모든 시각은 UTC 기준 tz-aware datetime.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Optional


# ============================================================
# Enums
# ============================================================

class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    """국내주식 호가구분."""
    LIMIT = "limit"              # 지정가
    MARKET = "market"            # 시장가
    BEST = "best"                # 최유리지정가
    PRIMARY = "primary"          # 최우선지정가
    CONDITIONAL = "conditional"  # 조건부지정가


class TimeInForce(str, Enum):
    DAY = "day"  # 당일
    IOC = "ioc"  # 즉시체결 후 잔량취소
    FOK = "fok"  # 전량 즉시체결 또는 취소


class OrderStatus(str, Enum):
    PENDING = "pending"                     # 클라이언트 측, 전송 직전
    SUBMITTED = "submitted"                 # 전송 완료, 미접수
    ACCEPTED = "accepted"                   # 접수 완료
    PARTIALLY_FILLED = "partially_filled"   # 일부 체결
    FILLED = "filled"                       # 전량 체결
    CANCELLED = "cancelled"                 # 취소
    REJECTED = "rejected"                   # 거부
    EXPIRED = "expired"                     # 만료


_TERMINAL_STATUSES = {
    OrderStatus.FILLED,
    OrderStatus.CANCELLED,
    OrderStatus.REJECTED,
    OrderStatus.EXPIRED,
}


def _ensure_tz_aware(ts: datetime, field_name: str) -> None:
    if ts.tzinfo is None:
        raise ValueError(f"{field_name} must be tz-aware datetime")


# ============================================================
# Quote (시세)
# ============================================================

@dataclass(frozen=True, slots=True)
class Quote:
    """현재가 스냅샷."""
    symbol: str
    last: Decimal
    bid: Decimal
    ask: Decimal
    bid_size: int
    ask_size: int
    volume: int
    open: Decimal
    high: Decimal
    low: Decimal
    prev_close: Decimal
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _ensure_tz_aware(self.timestamp, "timestamp")
        if self.last < 0:
            raise ValueError("last price cannot be negative")
        if self.bid_size < 0 or self.ask_size < 0:
            raise ValueError("bid/ask size cannot be negative")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / Decimal(2)
        return self.last

    @property
    def change(self) -> Decimal:
        return self.last - self.prev_close

    @property
    def change_ratio(self) -> Decimal:
        if self.prev_close == 0:
            return Decimal(0)
        return (self.last - self.prev_close) / self.prev_close


# ============================================================
# Bar (OHLCV)
# ============================================================

@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    interval: str  # "1m", "5m", "D", "W", "M"
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _ensure_tz_aware(self.timestamp, "timestamp")
        if self.high < self.low:
            raise ValueError(f"high({self.high}) < low({self.low})")
        if not (self.low <= self.open <= self.high):
            raise ValueError("open out of [low, high]")
        if not (self.low <= self.close <= self.high):
            raise ValueError("close out of [low, high]")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")


# ============================================================
# Position (보유 포지션)
# ============================================================

@dataclass(frozen=True, slots=True)
class Position:
    symbol: str
    quantity: int                # 보유 수량
    available_quantity: int      # 매도 가능 수량
    avg_price: Decimal           # 평균 매수가
    current_price: Decimal       # 현재가
    market_value: Decimal        # 평가금액
    cost_basis: Decimal          # 매입금액
    unrealized_pnl: Decimal      # 평가손익
    unrealized_pnl_ratio: Decimal  # 평가수익률 (0.05 = 5%)
    realized_pnl: Decimal = Decimal(0)
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if self.quantity < 0:
            raise ValueError("quantity cannot be negative")
        if self.available_quantity < 0:
            raise ValueError("available_quantity cannot be negative")
        if self.available_quantity > self.quantity:
            raise ValueError("available_quantity > quantity")


# ============================================================
# Balance (계좌 잔고)
# ============================================================

@dataclass(frozen=True, slots=True)
class Balance:
    cash: Decimal                # 예수금
    available_cash: Decimal      # 주문가능금액
    total_equity: Decimal        # 총평가금액
    buying_power: Decimal        # 매수가능금액
    total_pnl: Decimal           # 총평가손익
    pnl_ratio: Decimal           # 수익률 (0.025 = 2.5%)
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _ensure_tz_aware(self.timestamp, "timestamp")


# ============================================================
# Order (주문)
# ============================================================

@dataclass(frozen=True, slots=True)
class OrderRequest:
    """주문 요청. 외부에서 생성하여 broker.place_order()에 전달."""
    client_order_id: str         # 멱등성 키 (전략·시그널·종목·타임스탬프 기반)
    symbol: str
    side: OrderSide
    quantity: int
    order_type: OrderType = OrderType.LIMIT
    price: Optional[Decimal] = None       # MARKET이면 None
    time_in_force: TimeInForce = TimeInForce.DAY

    def __post_init__(self) -> None:
        if not self.client_order_id:
            raise ValueError("client_order_id is required")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.order_type == OrderType.MARKET:
            if self.price is not None:
                raise ValueError("MARKET order must not have price")
        else:
            if self.price is None or self.price <= 0:
                raise ValueError(f"{self.order_type.value} order requires positive price")


@dataclass(frozen=True, slots=True)
class Order:
    """체결 진행 상태를 포함한 주문 상태."""
    broker_order_id: str         # 키움이 부여한 주문번호
    client_order_id: str         # 클라이언트 멱등성 키
    symbol: str
    side: OrderSide
    order_type: OrderType
    time_in_force: TimeInForce
    quantity: int
    price: Optional[Decimal]     # 지정가 가격 (MARKET이면 None)
    filled_quantity: int
    avg_fill_price: Optional[Decimal]
    status: OrderStatus
    submitted_at: datetime
    updated_at: datetime
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _ensure_tz_aware(self.submitted_at, "submitted_at")
        _ensure_tz_aware(self.updated_at, "updated_at")
        if self.filled_quantity < 0:
            raise ValueError("filled_quantity cannot be negative")
        if self.filled_quantity > self.quantity:
            raise ValueError("filled_quantity > quantity")

    @property
    def remaining_quantity(self) -> int:
        return self.quantity - self.filled_quantity

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    @property
    def is_open(self) -> bool:
        return not self.is_terminal


# ============================================================
# Trade (체결)
# ============================================================

@dataclass(frozen=True, slots=True)
class Trade:
    trade_id: str
    broker_order_id: str
    symbol: str
    side: OrderSide
    quantity: int
    price: Decimal
    commission: Decimal
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _ensure_tz_aware(self.timestamp, "timestamp")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.price <= 0:
            raise ValueError("price must be positive")

    @property
    def gross_value(self) -> Decimal:
        return self.price * Decimal(self.quantity)

    @property
    def net_value(self) -> Decimal:
        """매수: gross + commission, 매도: gross - commission."""
        if self.side == OrderSide.BUY:
            return self.gross_value + self.commission
        return self.gross_value - self.commission
