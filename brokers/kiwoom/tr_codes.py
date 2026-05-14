"""
키움 REST API ID 상수
=====================

키움 OpenAPI(openapi.kiwoom.com)의 API ID를 한 곳에 집중 관리.

API ID는 키움 가이드 변경 시 본 파일만 수정하면 된다.
"""

from __future__ import annotations

from enum import Enum
from typing import Final


class KiwoomEndpoint(str, Enum):
    """키움 REST API 엔드포인트 경로."""
    # 인증
    OAUTH_TOKEN = "/oauth2/token"
    OAUTH_REVOKE = "/oauth2/revoke"

    # 계좌
    ACCOUNT = "/api/dostk/acnt"

    # 주식 정보 / 시세
    STOCK_INFO = "/api/dostk/stkinfo"

    # 차트 (OHLCV)
    CHART = "/api/dostk/chart"

    # 주문
    ORDER = "/api/dostk/ordr"

    # 시세 마켓 데이터
    MARKET = "/api/dostk/mrkcond"


class KiwoomApiId(str, Enum):
    """키움 API ID (TR Code).

    명명 규약:
        ka10xxx: 시세·정보 조회
        kt00xxx: 계좌 조회
        kt10xxx: 주문 실행
        au10xxx: 인증

    ※ 본 상수는 키움 가이드 문서를 바탕으로 한 1차 매핑이다.
      실제 사용 전 가이드(openapi.kiwoom.com/guide)에서 최종 확인 필요.
    """
    # === 인증 ===
    TOKEN_ISSUE = "au10001"
    TOKEN_REVOKE = "au10002"

    # === 시세 조회 ===
    STOCK_BASIC_INFO = "ka10001"        # 주식 기본정보
    STOCK_PRICE = "ka10004"             # 주식 호가
    STOCK_TRADE_INFO = "ka10005"        # 주식 거래원
    QUOTE_DETAIL = "ka10007"            # 시세표성 정보

    # === 차트 (OHLCV) ===
    MINUTE_CHART = "ka10080"            # 분봉
    DAILY_CHART = "ka10081"             # 일봉
    WEEKLY_CHART = "ka10082"            # 주봉
    MONTHLY_CHART = "ka10083"           # 월봉

    # === 계좌 ===
    DEPOSIT = "kt00001"                 # 예수금 조회
    ACCOUNT_DETAIL = "kt00004"          # 계좌평가현황 요청
    DAILY_PROFIT = "kt00016"            # 일별 손익
    BALANCE = "kt00018"                 # 계좌평가잔고

    # === 주문 ===
    OPEN_ORDERS = "kt00007"             # 미체결 조회
    EXECUTED_ORDERS = "kt00009"         # 체결내역

    ORDER_BUY = "kt10000"               # 주식 매수 주문
    ORDER_SELL = "kt10001"              # 주식 매도 주문
    ORDER_MODIFY = "kt10002"            # 주식 정정 주문
    ORDER_CANCEL = "kt10003"            # 주식 취소 주문


# ============================================================
# 차트 interval → 키움 API ID 매핑
# ============================================================

INTERVAL_TO_API_ID: Final[dict[str, KiwoomApiId]] = {
    "1m": KiwoomApiId.MINUTE_CHART,
    "3m": KiwoomApiId.MINUTE_CHART,
    "5m": KiwoomApiId.MINUTE_CHART,
    "10m": KiwoomApiId.MINUTE_CHART,
    "15m": KiwoomApiId.MINUTE_CHART,
    "30m": KiwoomApiId.MINUTE_CHART,
    "60m": KiwoomApiId.MINUTE_CHART,
    "1h": KiwoomApiId.MINUTE_CHART,
    "D": KiwoomApiId.DAILY_CHART,
    "W": KiwoomApiId.WEEKLY_CHART,
    "M": KiwoomApiId.MONTHLY_CHART,
}


# ============================================================
# Base URLs
# ============================================================

BASE_URL_PROD: Final[str] = "https://api.kiwoom.com"
BASE_URL_MOCK: Final[str] = "https://mockapi.kiwoom.com"

WS_URL_PROD: Final[str] = "wss://api.kiwoom.com:10000/api/dostk/websocket"
WS_URL_MOCK: Final[str] = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"


# ============================================================
# Rate Limits (키움 공식 가이드 기준 보수적 설정)
# ============================================================

RATE_LIMIT_PER_SECOND: Final[int] = 5     # 초당 5건
RATE_LIMIT_PER_DAY: Final[int] = 100_000  # 일별 한도 (정확한 값은 가이드 확인)
