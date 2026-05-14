"""
KIS REST API TR ID 상수
=======================

한국투자증권 OpenAPI의 TR ID와 엔드포인트를 한 곳에 집중 관리.

명명 규약:
    - TTTCxxxxR/U: 실전투자 (R=조회, U=주문)
    - VTTCxxxxR/U: 모의투자
    - FHKSTxxxxx: 시세
"""

from __future__ import annotations

from enum import Enum
from typing import Final


class KISEndpoint(str, Enum):
    """KIS REST API 엔드포인트 경로."""
    # 인증
    OAUTH_TOKEN = "/oauth2/tokenP"
    OAUTH_REVOKE = "/oauth2/revokeP"
    HASHKEY = "/uapi/hashkey"

    # 시세
    PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
    DAILY_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
    MINUTE_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"

    # 계좌
    BALANCE = "/uapi/domestic-stock/v1/trading/inquire-balance"
    OPEN_ORDERS = "/uapi/domestic-stock/v1/trading/inquire-psbl-rvsecncl"
    DAILY_ORDERS = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"

    # 주문
    ORDER_CASH = "/uapi/domestic-stock/v1/trading/order-cash"
    ORDER_CREDIT = "/uapi/domestic-stock/v1/trading/order-credit"
    ORDER_MODIFY = "/uapi/domestic-stock/v1/trading/order-rvsecncl"


class KISTrId:
    """KIS TR ID. 실전/모의 환경별로 분리."""

    class Real:
        """실전투자 TR ID."""
        ORDER_BUY = "TTTC0802U"          # 주식 현금 매수
        ORDER_SELL = "TTTC0801U"         # 주식 현금 매도
        ORDER_MODIFY = "TTTC0803U"       # 주식 정정/취소
        BALANCE = "TTTC8434R"            # 주식 잔고
        OPEN_ORDERS = "TTTC8036R"        # 미체결
        DAILY_ORDERS = "TTTC8001R"       # 당일 체결
        PRICE = "FHKST01010100"          # 현재가
        DAILY_CHART = "FHKST03010100"    # 일봉
        MINUTE_CHART = "FHKST03010200"   # 분봉

    class Mock:
        """모의투자 TR ID."""
        ORDER_BUY = "VTTC0802U"
        ORDER_SELL = "VTTC0801U"
        ORDER_MODIFY = "VTTC0803U"
        BALANCE = "VTTC8434R"
        OPEN_ORDERS = "VTTC8036R"
        DAILY_ORDERS = "VTTC8001R"
        # 시세는 실전·모의 공통
        PRICE = "FHKST01010100"
        DAILY_CHART = "FHKST03010100"
        MINUTE_CHART = "FHKST03010200"


# ============================================================
# Base URLs
# ============================================================

BASE_URL_PROD: Final[str] = "https://openapi.koreainvestment.com:9443"
BASE_URL_MOCK: Final[str] = "https://openapivts.koreainvestment.com:29443"

WS_URL_PROD: Final[str] = "ws://ops.koreainvestment.com:21000"
WS_URL_MOCK: Final[str] = "ws://ops.koreainvestment.com:31000"


# ============================================================
# Rate Limits (KIS 공식)
#   실전: 초당 20건
#   모의: 초당 2건
# ============================================================

RATE_LIMIT_PROD: Final[int] = 20
RATE_LIMIT_MOCK: Final[int] = 2


# ============================================================
# 호가구분 코드 (KIS ORD_DVSN)
# ============================================================
# 00: 지정가
# 01: 시장가
# 02: 조건부지정가
# 03: 최유리지정가
# 04: 최우선지정가
# 05: 장전 시간외
# 06: 장후 시간외
# 07: 시간외 단일가
# 11: IOC 지정가
# 12: FOK 지정가
# 13: IOC 시장가
# 14: FOK 시장가
# 15: IOC 최유리
# 16: FOK 최유리

KIS_ORDER_TYPE_CODES: Final[dict[str, str]] = {
    "limit_day": "00",
    "market_day": "01",
    "conditional_day": "02",
    "best_day": "03",
    "primary_day": "04",
    "limit_ioc": "11",
    "limit_fok": "12",
    "market_ioc": "13",
    "market_fok": "14",
    "best_ioc": "15",
    "best_fok": "16",
}
