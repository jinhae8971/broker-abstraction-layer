"""
키움증권 REST API 어댑터
========================

키움 OpenAPI (https://openapi.kiwoom.com) REST 기반 BrokerInterface 구현.

Quick Start:
    from brokers.kiwoom import KiwoomBroker

    async with KiwoomBroker(
        app_key=os.environ["KIWOOM_APP_KEY"],
        app_secret=os.environ["KIWOOM_APP_SECRET"],
        account_no="0000000000",
        is_mock=True,  # 모의투자
    ) as broker:
        balance = await broker.get_balance()

Environment variables (recommended):
    KIWOOM_APP_KEY      : 발급받은 App Key
    KIWOOM_APP_SECRET   : 발급받은 Secret Key
    KIWOOM_ACCOUNT_NO   : 계좌번호 (10자리)
"""

from brokers.kiwoom.adapter import KiwoomBroker
from brokers.kiwoom.auth import KiwoomTokenManager
from brokers.kiwoom.rest_client import KiwoomRestClient, TokenBucket

__all__ = [
    "KiwoomBroker",
    "KiwoomTokenManager",
    "KiwoomRestClient",
    "TokenBucket",
]
