"""
KIS 어댑터 단위 테스트
======================

키움 테스트와 동일한 패턴 — mock httpx로 외부 호출 없이 검증.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from brokers.exceptions import (
    AuthenticationError,
    InsufficientFundsError,
    InvalidOrderError,
)
from brokers.kis.auth import KISTokenManager
from brokers.kis.mappings import (
    KIS_TO_ORDER_SIDE,
    ORDER_TYPE_TO_KIS,
    decode_order_status,
    decode_order_type,
    encode_order_type,
)
from brokers.kis.rest_client import KISRestClient, KISTokenBucket
from brokers.kis.tr_codes import KISEndpoint, KISTrId
from brokers.models import OrderSide, OrderStatus, OrderType, TimeInForce


def _mock_response(status_code: int, json_data: dict) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.text = str(json_data)
    resp.headers = {}
    resp.json = MagicMock(return_value=json_data)
    return resp


# ============================================================
# 매핑
# ============================================================

class TestKISMappings:
    def test_order_type_basic_mappings(self):
        assert encode_order_type(OrderType.LIMIT, TimeInForce.DAY) == "00"
        assert encode_order_type(OrderType.MARKET, TimeInForce.DAY) == "01"
        assert encode_order_type(OrderType.LIMIT, TimeInForce.IOC) == "11"
        assert encode_order_type(OrderType.LIMIT, TimeInForce.FOK) == "12"

    def test_order_type_round_trip(self):
        for (otype, tif), code in ORDER_TYPE_TO_KIS.items():
            decoded_type, decoded_tif = decode_order_type(code)
            assert decoded_type == otype
            assert decoded_tif == tif

    def test_unsupported_combination_raises(self):
        # CONDITIONAL + IOC는 KIS도 미지원
        with pytest.raises(ValueError):
            encode_order_type(OrderType.CONDITIONAL, TimeInForce.IOC)

    def test_side_mapping(self):
        assert KIS_TO_ORDER_SIDE["01"] == OrderSide.SELL
        assert KIS_TO_ORDER_SIDE["02"] == OrderSide.BUY

    def test_order_status_decode_cancelled(self):
        assert decode_order_status("Y", 50, 100) == OrderStatus.CANCELLED

    def test_order_status_decode_rejected(self):
        assert decode_order_status("N", 0, 100, rjct_qty=100) == OrderStatus.REJECTED

    def test_order_status_decode_filled(self):
        assert decode_order_status("N", 0, 100) == OrderStatus.FILLED

    def test_order_status_decode_partial(self):
        assert decode_order_status("N", 30, 100) == OrderStatus.PARTIALLY_FILLED

    def test_order_status_decode_accepted(self):
        assert decode_order_status("N", 100, 100) == OrderStatus.ACCEPTED


# ============================================================
# TR ID 환경 분기
# ============================================================

class TestTrIdSelection:
    def test_real_tr_ids(self):
        assert KISTrId.Real.ORDER_BUY.startswith("TTTC")
        assert KISTrId.Real.BALANCE.startswith("TTTC")

    def test_mock_tr_ids(self):
        assert KISTrId.Mock.ORDER_BUY.startswith("VTTC")
        assert KISTrId.Mock.BALANCE.startswith("VTTC")

    def test_price_tr_id_shared(self):
        # 시세는 실전·모의 공통
        assert KISTrId.Real.PRICE == KISTrId.Mock.PRICE


# ============================================================
# Token Bucket
# ============================================================

class TestKISTokenBucket:
    @pytest.mark.asyncio
    async def test_burst_capacity(self):
        bucket = KISTokenBucket(rate_per_sec=20)
        import time
        start = time.monotonic()
        for _ in range(20):
            await bucket.acquire()
        assert time.monotonic() - start < 0.1


# ============================================================
# Token Manager
# ============================================================

class TestKISTokenManager:
    @pytest.mark.asyncio
    async def test_issues_token(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(return_value=_mock_response(200, {
            "access_token": "kis-token-xyz",
            "expires_in": 86400,
            "token_type": "Bearer",
        }))
        mgr = KISTokenManager(
            app_key="ak", app_secret="sk", is_mock=True,
            http_client=mock_client,
        )
        token = await mgr.get_token()
        assert token == "kis-token-xyz"

    @pytest.mark.asyncio
    async def test_reuses_token(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(return_value=_mock_response(200, {
            "access_token": "tok", "expires_in": 86400,
        }))
        mgr = KISTokenManager(
            app_key="ak", app_secret="sk", http_client=mock_client,
        )
        await mgr.get_token()
        await mgr.get_token()
        assert mock_client.post.call_count == 1

    @pytest.mark.asyncio
    async def test_auth_error_on_401(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(return_value=_mock_response(
            401, {"error": "invalid_client"},
        ))
        mgr = KISTokenManager(
            app_key="bad", app_secret="bad", http_client=mock_client,
        )
        with pytest.raises(AuthenticationError):
            await mgr.get_token()

    @pytest.mark.asyncio
    async def test_concurrent_issuance_single_call(self):
        call_count = 0

        def side_effect(*a, **kw):
            nonlocal call_count
            call_count += 1
            return _mock_response(200, {
                "access_token": f"tok-{call_count}",
                "expires_in": 86400,
            })

        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(side_effect=side_effect)
        mgr = KISTokenManager(
            app_key="ak", app_secret="sk", http_client=mock_client,
        )
        results = await asyncio.gather(*[mgr.get_token() for _ in range(10)])
        assert len(set(results)) == 1
        assert call_count == 1


# ============================================================
# REST Client 에러 매핑
# ============================================================

class TestKISRestClientErrors:
    @pytest.mark.asyncio
    async def _make_client(self, response_data: dict, http_status: int = 200):
        mock_http = AsyncMock(spec=httpx.AsyncClient)
        mock_http.request = AsyncMock(return_value=_mock_response(
            http_status, response_data,
        ))
        token_mgr = MagicMock(spec=KISTokenManager)
        token_mgr.get_token = AsyncMock(return_value="t")
        token_mgr.get_hashkey = AsyncMock(return_value="hk")
        token_mgr.is_mock = True
        token_mgr.base_url = "https://openapivts.koreainvestment.com:29443"
        token_mgr.app_key = "ak"
        token_mgr.app_secret = "sk"
        return KISRestClient(
            token_mgr=token_mgr,
            http_client=mock_http,
            max_retries=0,
        )

    @pytest.mark.asyncio
    async def test_insufficient_funds_mapped(self):
        client = await self._make_client({
            "rt_cd": "1",
            "msg_cd": "APBK0918",
            "msg1": "주문가능금액 부족",
        })
        with pytest.raises(InsufficientFundsError) as exc:
            await client.post(
                endpoint=KISEndpoint.ORDER_CASH,
                tr_id="VTTC0802U",
                body={"x": "y"},
                require_hashkey=False,
            )
        assert exc.value.broker_code == "APBK0918"

    @pytest.mark.asyncio
    async def test_invalid_order_mapped(self):
        client = await self._make_client({
            "rt_cd": "1",
            "msg_cd": "APBK1620",
            "msg1": "주문 정보 오류",
        })
        with pytest.raises(InvalidOrderError):
            await client.post(
                endpoint=KISEndpoint.ORDER_CASH,
                tr_id="VTTC0802U", body={}, require_hashkey=False,
            )

    @pytest.mark.asyncio
    async def test_success_passes_through(self):
        client = await self._make_client({
            "rt_cd": "0",
            "msg1": "정상",
            "output": {"stck_prpr": "70000"},
        })
        data = await client.get(
            endpoint=KISEndpoint.PRICE,
            tr_id="FHKST01010100",
            params={"FID_INPUT_ISCD": "005930"},
        )
        assert data["output"]["stck_prpr"] == "70000"


# ============================================================
# KISBroker 메타·검증
# ============================================================

class TestKISBrokerMeta:
    def test_valid_account(self):
        from brokers.kis.adapter import KISBroker
        broker = KISBroker(
            app_key="ak", app_secret="sk",
            account_no="12345678-01", is_mock=True,
        )
        assert broker.broker_name == "kis"
        assert broker.is_mock is True
        assert broker.account_no == "1234****-01"

    def test_invalid_account_no_dash(self):
        from brokers.kis.adapter import KISBroker
        with pytest.raises(ValueError, match="CANO-PRDT_CD"):
            KISBroker(
                app_key="ak", app_secret="sk",
                account_no="1234567801",
            )

    def test_invalid_account_wrong_lengths(self):
        from brokers.kis.adapter import KISBroker
        with pytest.raises(ValueError, match="8 digits"):
            KISBroker(
                app_key="ak", app_secret="sk",
                account_no="123-01",
            )


# ============================================================
# 응답 파서
# ============================================================

class TestKISBrokerParsers:
    def _make_broker(self):
        from brokers.kis.adapter import KISBroker
        return KISBroker(
            app_key="ak", app_secret="sk",
            account_no="12345678-01", is_mock=True,
        )

    def test_parse_balance(self):
        broker = self._make_broker()
        data = {
            "output1": [],
            "output2": [{
                "dnca_tot_amt": "5000000",
                "tot_evlu_amt": "7000000",
                "evlu_pfls_smtl_amt": "200000",
                "nxdy_excc_amt": "4800000",
                "prvs_rcdl_excc_amt": "5000000",
            }],
        }
        balance = broker._parse_balance(data)
        assert balance.cash == Decimal("5000000")
        assert balance.total_equity == Decimal("7000000")
        assert balance.total_pnl == Decimal("200000")
        assert balance.available_cash == Decimal("4800000")

    def test_parse_balance_empty(self):
        broker = self._make_broker()
        balance = broker._parse_balance({"output1": [], "output2": []})
        assert balance.cash == Decimal(0)
        assert balance.total_equity == Decimal(0)

    def test_parse_positions(self):
        broker = self._make_broker()
        data = {
            "output1": [
                {
                    "pdno": "005930",
                    "hldg_qty": "10",
                    "ord_psbl_qty": "10",
                    "pchs_avg_pric": "70000",
                    "prpr": "72000",
                    "evlu_amt": "720000",
                },
                {
                    "pdno": "000660",
                    "hldg_qty": "0",  # 잔량 없음
                    "ord_psbl_qty": "0",
                    "pchs_avg_pric": "100000",
                    "prpr": "110000",
                    "evlu_amt": "0",
                },
            ],
        }
        positions = broker._parse_positions(data)
        assert len(positions) == 1
        assert positions[0].symbol == "005930"
        assert positions[0].quantity == 10
        assert positions[0].avg_price == Decimal("70000")

    def test_parse_quote(self):
        broker = self._make_broker()
        data = {
            "output": {
                "stck_prpr": "70000",
                "stck_bidp": "69900",
                "stck_askp": "70100",
                "bidp_rsqn1": "1000",
                "askp_rsqn1": "1500",
                "acml_vol": "1234567",
                "stck_oprc": "69500",
                "stck_hgpr": "70500",
                "stck_lwpr": "69000",
                "stck_sdpr": "69200",
            },
        }
        quote = broker._parse_quote("005930", data)
        assert quote.last == Decimal("70000")
        assert quote.bid == Decimal("69900")
        assert quote.ask == Decimal("70100")
        assert quote.volume == 1234567
