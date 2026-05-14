"""
키움 OpenAPI 코드·상수
======================

API ID, 엔드포인트, 매매구분 코드, 환경별 URL 등 키움 가이드 기반 상수를
한 곳에 집중 관리한다.

가이드 변경 시 본 파일만 수정하면 다른 모듈은 영향받지 않는다.
참고: https://openapi.kiwoom.com/guide
"""

from __future__ import annotations

from enum import Enum
from typing import Final

from kiwoom.models import OrderSide, OrderStatus, OrderType, TimeInForce


# ============================================================
# 환경별 base URL
# ============================================================

BASE_URL_PROD: Final[str] = "https://api.kiwoom.com"
BASE_URL_MOCK: Final[str] = "https://mockapi.kiwoom.com"

WS_URL_PROD: Final[str] = "wss://api.kiwoom.com:10000/api/dostk/websocket"
WS_URL_MOCK: Final[str] = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"


# ============================================================
# Rate Limits (키움 가이드 기준 보수적 설정)
# ============================================================

RATE_LIMIT_PER_SECOND: Final[int] = 5
RATE_LIMIT_PER_DAY: Final[int] = 100_000


# ============================================================
# 엔드포인트
# ============================================================

class Endpoint(str, Enum):
    """키움 REST API 엔드포인트 경로."""
    OAUTH_TOKEN = "/oauth2/token"
    OAUTH_REVOKE = "/oauth2/revoke"

    ACCOUNT = "/api/dostk/acnt"
    STOCK_INFO = "/api/dostk/stkinfo"
    CHART = "/api/dostk/chart"
    ORDER = "/api/dostk/ordr"
    MARKET = "/api/dostk/mrkcond"


# ============================================================
# API ID (TR Code)
# ============================================================

class ApiId(str, Enum):
    """키움 API ID.

    명명 규약:
        ka10xxx: 시세·정보 조회
        kt00xxx: 계좌 조회
        kt10xxx: 주문 실행
        au10xxx: 인증
    """
    # 인증
    TOKEN_ISSUE = "au10001"
    TOKEN_REVOKE = "au10002"

    # 시세 조회
    STOCK_BASIC_INFO = "ka10001"
    STOCK_PRICE = "ka10004"
    STOCK_TRADE_INFO = "ka10005"
    QUOTE_DETAIL = "ka10007"

    # 차트 (OHLCV)
    MINUTE_CHART = "ka10080"
    DAILY_CHART = "ka10081"
    WEEKLY_CHART = "ka10082"
    MONTHLY_CHART = "ka10083"

    # 계좌
    DEPOSIT = "kt00001"
    ACCOUNT_DETAIL = "kt00004"
    DAILY_PROFIT = "kt00016"
    BALANCE = "kt00018"

    # 주문
    OPEN_ORDERS = "kt00007"
    EXECUTED_ORDERS = "kt00009"

    ORDER_BUY = "kt10000"
    ORDER_SELL = "kt10001"
    ORDER_MODIFY = "kt10002"
    ORDER_CANCEL = "kt10003"


# ============================================================
# 차트 interval → API ID 매핑
# ============================================================

INTERVAL_TO_API_ID: Final[dict[str, ApiId]] = {
    "1m": ApiId.MINUTE_CHART,
    "3m": ApiId.MINUTE_CHART,
    "5m": ApiId.MINUTE_CHART,
    "10m": ApiId.MINUTE_CHART,
    "15m": ApiId.MINUTE_CHART,
    "30m": ApiId.MINUTE_CHART,
    "60m": ApiId.MINUTE_CHART,
    "1h": ApiId.MINUTE_CHART,
    "D": ApiId.DAILY_CHART,
    "W": ApiId.WEEKLY_CHART,
    "M": ApiId.MONTHLY_CHART,
}


# ============================================================
# 매매구분 (side)
# ============================================================
# 키움: 1=매도, 2=매수

SIDE_TO_KIWOOM: Final[dict[OrderSide, str]] = {
    OrderSide.BUY: "2",
    OrderSide.SELL: "1",
}

KIWOOM_TO_SIDE: Final[dict[str, OrderSide]] = {
    v: k for k, v in SIDE_TO_KIWOOM.items()
}


# ============================================================
# 호가구분 (매매구분/주문유형)
# ============================================================
# 키움 매매구분 코드 (국내주식):
#   00: 보통(지정가)
#   03: 시장가
#   05: 조건부지정가
#   06: 최유리지정가
#   07: 최우선지정가
#   10: 보통(IOC)
#   13: 시장가(IOC)
#   16: 최유리(IOC)
#   20: 보통(FOK)
#   23: 시장가(FOK)
#   26: 최유리(FOK)

ORDER_TYPE_TO_KIWOOM: Final[dict[tuple[OrderType, TimeInForce], str]] = {
    # DAY
    (OrderType.LIMIT, TimeInForce.DAY): "00",
    (OrderType.MARKET, TimeInForce.DAY): "03",
    (OrderType.CONDITIONAL, TimeInForce.DAY): "05",
    (OrderType.BEST, TimeInForce.DAY): "06",
    (OrderType.PRIMARY, TimeInForce.DAY): "07",
    # IOC
    (OrderType.LIMIT, TimeInForce.IOC): "10",
    (OrderType.MARKET, TimeInForce.IOC): "13",
    (OrderType.BEST, TimeInForce.IOC): "16",
    # FOK
    (OrderType.LIMIT, TimeInForce.FOK): "20",
    (OrderType.MARKET, TimeInForce.FOK): "23",
    (OrderType.BEST, TimeInForce.FOK): "26",
}

KIWOOM_TO_ORDER_TYPE: Final[dict[str, tuple[OrderType, TimeInForce]]] = {
    v: k for k, v in ORDER_TYPE_TO_KIWOOM.items()
}


def encode_order_type(order_type: OrderType, tif: TimeInForce) -> str:
    """공통 (OrderType, TIF) → 키움 매매구분 코드."""
    key = (order_type, tif)
    if key not in ORDER_TYPE_TO_KIWOOM:
        raise ValueError(
            f"Kiwoom does not support combination: "
            f"type={order_type.value}, tif={tif.value}"
        )
    return ORDER_TYPE_TO_KIWOOM[key]


def decode_order_type(kiwoom_code: str) -> tuple[OrderType, TimeInForce]:
    """키움 매매구분 코드 → 공통 (OrderType, TIF)."""
    if kiwoom_code not in KIWOOM_TO_ORDER_TYPE:
        raise ValueError(f"Unknown Kiwoom order type code: {kiwoom_code!r}")
    return KIWOOM_TO_ORDER_TYPE[kiwoom_code]


# ============================================================
# 주문 상태 매핑
# ============================================================

ORDER_STATUS_FROM_KIWOOM: Final[dict[str, OrderStatus]] = {
    "접수": OrderStatus.ACCEPTED,
    "체결": OrderStatus.FILLED,
    "부분체결": OrderStatus.PARTIALLY_FILLED,
    "확인": OrderStatus.ACCEPTED,
    "취소": OrderStatus.CANCELLED,
    "거부": OrderStatus.REJECTED,
}


def decode_order_status(
    kiwoom_status: str, remaining_qty: int, total_qty: int
) -> OrderStatus:
    """키움 상태 문자열 + 잔량을 합쳐 정확한 OrderStatus 추론.

    키움은 "체결"이라는 표현이 부분/전량 모두에 쓰일 수 있어
    잔량 기반으로 명확히 구분한다.
    """
    if kiwoom_status in ("취소", "거부"):
        return ORDER_STATUS_FROM_KIWOOM[kiwoom_status]
    if remaining_qty == 0 and total_qty > 0:
        return OrderStatus.FILLED
    if 0 < remaining_qty < total_qty:
        return OrderStatus.PARTIALLY_FILLED
    return OrderStatus.ACCEPTED
