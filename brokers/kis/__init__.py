"""
KIS (한국투자증권) REST API 어댑터
==================================

KIS Developers (https://apiportal.koreainvestment.com) REST API 기반
BrokerInterface 구현.

Quick Start:
    from brokers.kis import KISBroker

    async with KISBroker(
        app_key=os.environ["KIS_APP_KEY"],
        app_secret=os.environ["KIS_APP_SECRET"],
        account_no="00000000-01",  # CANO + ACNT_PRDT_CD
        is_mock=True,
    ) as broker:
        balance = await broker.get_balance()
"""

from brokers.kis.adapter import KISBroker
from brokers.kis.auth import KISTokenManager
from brokers.kis.rest_client import KISRestClient

__all__ = [
    "KISBroker",
    "KISTokenManager",
    "KISRestClient",
]
