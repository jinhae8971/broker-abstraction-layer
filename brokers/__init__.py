"""
Broker Abstraction Layer
========================

증권사별 구현체(KIS, Kiwoom, Paper)를 공통 인터페이스로 추상화한다.
전략 레이어는 본 패키지의 BrokerInterface에만 의존하며,
구현체 교체 시 전략 코드는 수정되지 않는다.

Usage:
    from brokers import BrokerInterface
    from brokers.kiwoom import KiwoomBroker

    broker: BrokerInterface = KiwoomBroker(app_key=..., app_secret=...)
    balance = await broker.get_balance()
"""

from brokers.interface import BrokerInterface
from brokers.models import (
    Balance,
    Bar,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    Quote,
    TimeInForce,
    Trade,
)
from brokers.exceptions import (
    AuthenticationError,
    BrokerError,
    InsufficientFundsError,
    InvalidOrderError,
    MarketClosedError,
    OrderNotFoundError,
    RateLimitError,
    SymbolNotFoundError,
    TransportError,
)

__all__ = [
    # Interface
    "BrokerInterface",
    # Models
    "Balance",
    "Bar",
    "Order",
    "OrderRequest",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "Position",
    "Quote",
    "TimeInForce",
    "Trade",
    # Exceptions
    "AuthenticationError",
    "BrokerError",
    "InsufficientFundsError",
    "InvalidOrderError",
    "MarketClosedError",
    "OrderNotFoundError",
    "RateLimitError",
    "SymbolNotFoundError",
    "TransportError",
]

__version__ = "0.1.0"
