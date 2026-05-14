"""
kiwoom — 키움증권 자동매매 SDK
==============================

키움 OpenAPI 기반 비동기 자동매매 라이브러리.

Quick Start:
    import asyncio, os
    from decimal import Decimal
    from kiwoom import Broker, OrderRequest, OrderSide, OrderType

    async def main():
        async with Broker(
            app_key=os.environ["KIWOOM_APP_KEY"],
            app_secret=os.environ["KIWOOM_APP_SECRET"],
            account_no=os.environ["KIWOOM_ACCOUNT_NO"],
            is_mock=True,
        ) as broker:
            balance = await broker.get_balance()
            print(f"예수금: {balance.cash:,}원")

            quote = await broker.get_quote("005930")
            print(f"삼성전자: {quote.last:,}원")

    asyncio.run(main())
"""

from kiwoom.auth import TokenManager
from kiwoom.broker import Broker
from kiwoom.codes import (
    KIWOOM_TO_ORDER_TYPE,
    KIWOOM_TO_SIDE,
    ORDER_TYPE_TO_KIWOOM,
    SIDE_TO_KIWOOM,
    ApiId,
    Endpoint,
    decode_order_status,
    decode_order_type,
    encode_order_type,
)
from kiwoom.exceptions import (
    AuthenticationError,
    InsufficientFundsError,
    InvalidOrderError,
    KiwoomError,
    MarketClosedError,
    OrderNotFoundError,
    OrderRejectedError,
    PermissionDeniedError,
    RateLimitError,
    SymbolNotFoundError,
    TransportError,
)
from kiwoom.models import (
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
from kiwoom.rest import RestClient, TokenBucket

__version__ = "0.1.0"

__all__ = [
    # 핵심 진입점
    "Broker",
    # 모델
    "OrderRequest",
    "Order",
    "OrderSide",
    "OrderType",
    "OrderStatus",
    "TimeInForce",
    "Quote",
    "Bar",
    "Position",
    "Balance",
    "Trade",
    # 예외
    "KiwoomError",
    "AuthenticationError",
    "PermissionDeniedError",
    "SymbolNotFoundError",
    "InvalidOrderError",
    "InsufficientFundsError",
    "OrderRejectedError",
    "OrderNotFoundError",
    "MarketClosedError",
    "TransportError",
    "RateLimitError",
    # 저수준 (고급 사용)
    "TokenManager",
    "RestClient",
    "TokenBucket",
    "ApiId",
    "Endpoint",
    "SIDE_TO_KIWOOM",
    "KIWOOM_TO_SIDE",
    "ORDER_TYPE_TO_KIWOOM",
    "KIWOOM_TO_ORDER_TYPE",
    "encode_order_type",
    "decode_order_type",
    "decode_order_status",
]
