"""
키움 어댑터 단위 테스트
=======================

외부 API 호출 없이 다음을 검증:
    - 매핑 함수 (encode/decode)
    - TokenBucket 정확성
    - TokenManager 자동 갱신·동시성
    - REST 클라이언트 에러 매핑
    - Broker 응답 파서·메타
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from kiwoom import (
    ApiId,
    AuthenticationError,
    Broker,
    Endpoint,
    InsufficientFundsError,
    InvalidOrderError,
    KIWOOM_TO_ORDER_TYPE,
    ORDER_TYPE_TO_KIWOOM,
    OrderSide,
    OrderStatus,
    OrderType,
    SIDE_TO_KIWOOM,
    TimeInForce,
    decode_order_status,
    decode_order_type,
    encode_order_type,
)
from kiwoom.auth import TokenManager
from kiwoom.rest import RestClient, TokenBucket


# ============================================================
# Helpers
# ============================================================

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

class TestMappings:
    def test_side_mapping(self):
        assert SIDE_TO_KIWOOM[OrderSide.BUY] == "2"
        assert SIDE_TO_KIWOOM[OrderSide.SELL] == "1"

    def test_order_type_basic_combinations(self):
        assert encode_order_type(OrderType.LIMIT, TimeInForce.DAY) == "00"
        assert encode_order_type(OrderType.MARKET, TimeInForce.DAY) == "03"
        assert encode_order_type(OrderType.BEST, TimeInForce.DAY) == "06"
        assert encode_order_type(OrderType.LIMIT, TimeInForce.IOC) == "10"
        assert encode_order_type(OrderType.MARKET, TimeInForce.FOK) == "23"

    def test_order_type_round_trip(self):
        for (otype, tif), code in ORDER_TYPE_TO_KIWOOM.items():
            decoded_type, decoded_tif = decode_order_type(code)
            assert decoded_type == otype
            assert decoded_tif == tif

    def test_unsupported_combination_raises(self):
        with pytest.raises(ValueError, match="does not support"):
            encode_order_type(OrderType.CONDITIONAL, TimeInForce.IOC)

    def test_unknown_code_raises(self):
        with pytest.raises(ValueError, match="Unknown Kiwoom"):
            decode_order_type("99")

    def test_order_status_decode_filled(self):
        assert decode_order_status("체결", 0, 100) == OrderStatus.FILLED

    def test_order_status_decode_partial(self):
        assert decode_order_status("체결", 30, 100) == OrderStatus.PARTIALLY_FILLED

    def test_order_status_decode_cancelled(self):
        assert decode_order_status("취소", 50, 100) == OrderStatus.CANCELLED

    def test_order_status_decode_rejected(self):
        assert decode_order_status("거부", 100, 100) == OrderStatus.REJECTED

    def test_order_status_decode_accepted(self):
        assert decode_order_status("접수", 100, 100) == OrderStatus.ACCEPTED


# ============================================================
# Token Bucket
# ============================================================

class TestTokenBucket:
    @pytest.mark.asyncio
    async def test_initial_capacity_allows_burst(self):
        bucket = TokenBucket(rate_per_sec=5)
        start = time.monotonic()
        for _ in range(5):
            await bucket.acquire()
        elapsed = time.monotonic() - start
        assert elapsed < 0.1

    @pytest.mark.asyncio
    async def test_throttles_when_exhausted(self):
        bucket = TokenBucket(rate_per_sec=5)
        for _ in range(5):
            await bucket.acquire()
        start = time.monotonic()
        await bucket.acquire()
        elapsed = time.monotonic() - start
        # rate=5/s → 1 token 회복에 약 0.2s
        assert 0.15 < elapsed < 0.4

    @pytest.mark.asyncio
    async def test_invalid_rate_rejected(self):
        with pytest.raises(ValueError):
            TokenBucket(rate_per_sec=0)


# ============================================================
# Token Manager
# ============================================================

class TestTokenManager:
    @pytest.mark.asyncio
    async def test_issues_token_on_first_call(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        future_kst = datetime.now() + timedelta(hours=24)
        mock_client.post = AsyncMock(return_value=_mock_response(200, {
            "return_code": 0,
            "return_msg": "정상",
            "token": "fake-token-abc",
            "expires_dt": future_kst.strftime("%Y%m%d%H%M%S"),
        }))
        mgr = TokenManager(
            app_key="ak", app_secret="sk",
            is_mock=True, http_client=mock_client,
        )
        token = await mgr.get_token()
        assert token == "fake-token-abc"
        assert mock_client.post.call_count == 1

    @pytest.mark.asyncio
    async def test_reuses_valid_token(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        future_kst = datetime.now() + timedelta(hours=24)
        mock_client.post = AsyncMock(return_value=_mock_response(200, {
            "return_code": 0,
            "token": "reused",
            "expires_dt": future_kst.strftime("%Y%m%d%H%M%S"),
        }))
        mgr = TokenManager(
            app_key="ak", app_secret="sk", http_client=mock_client,
        )
        t1 = await mgr.get_token()
        t2 = await mgr.get_token()
        assert t1 == t2
        assert mock_client.post.call_count == 1

    @pytest.mark.asyncio
    async def test_auth_error_on_401(self):
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(return_value=_mock_response(
            401, {"message": "invalid credentials"},
        ))
        mgr = TokenManager(
            app_key="bad", app_secret="bad", http_client=mock_client,
        )
        with pytest.raises(AuthenticationError):
            await mgr.get_token()

    @pytest.mark.asyncio
    async def test_empty_credentials_rejected(self):
        with pytest.raises(ValueError):
            TokenManager(app_key="", app_secret="sk")
        with pytest.raises(ValueError):
            TokenManager(app_key="ak", app_secret="")

    @pytest.mark.asyncio
    async def test_concurrent_get_token_issues_once(self):
        call_count = 0

        def post_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            future_kst = datetime.now() + timedelta(hours=24)
            return _mock_response(200, {
                "return_code": 0,
                "token": f"tok-{call_count}",
                "expires_dt": future_kst.strftime("%Y%m%d%H%M%S"),
            })

        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_client.post = AsyncMock(side_effect=post_side_effect)
        mgr = TokenManager(
            app_key="ak", app_secret="sk", http_client=mock_client,
        )
        results = await asyncio.gather(*[mgr.get_token() for _ in range(10)])
        assert len(set(results)) == 1
        assert call_count == 1


# ============================================================
# REST Client 에러 매핑
# ============================================================

class TestRestClientErrorMapping:
    async def _make_client(self, response_data: dict, http_status: int = 200):
        mock_http = AsyncMock(spec=httpx.AsyncClient)
        mock_http.request = AsyncMock(return_value=_mock_response(
            http_status, response_data,
        ))
        token_mgr = MagicMock(spec=TokenManager)
        token_mgr.get_token = AsyncMock(return_value="fake-token")
        token_mgr.base_url = "https://mockapi.kiwoom.com"

        client = RestClient(
            token_mgr=token_mgr,
            http_client=mock_http,
            max_retries=0,
        )
        return client

    @pytest.mark.asyncio
    async def test_invalid_order_mapped(self):
        client = await self._make_client({
            "return_code": "9300",
            "return_msg": "잘못된 주문",
        })
        with pytest.raises(InvalidOrderError) as exc_info:
            await client.request(
                endpoint=Endpoint.ORDER,
                api_id=ApiId.ORDER_BUY,
                body={},
            )
        assert exc_info.value.broker_code == "9300"

    @pytest.mark.asyncio
    async def test_insufficient_funds_mapped(self):
        client = await self._make_client({
            "return_code": "9301",
            "return_msg": "주문가능금액 부족",
        })
        with pytest.raises(InsufficientFundsError):
            await client.request(
                endpoint=Endpoint.ORDER,
                api_id=ApiId.ORDER_BUY,
                body={},
            )

    @pytest.mark.asyncio
    async def test_success_passes_through(self):
        client = await self._make_client({
            "return_code": 0,
            "return_msg": "정상",
            "cur_prc": "70000",
        })
        data = await client.request(
            endpoint=Endpoint.STOCK_INFO,
            api_id=ApiId.STOCK_BASIC_INFO,
            body={"stk_cd": "005930"},
        )
        assert data["cur_prc"] == "70000"

    @pytest.mark.asyncio
    async def test_401_raises_auth_error(self):
        client = await self._make_client(
            {"message": "unauthorized"},
            http_status=401,
        )
        with pytest.raises(AuthenticationError):
            await client.request(
                endpoint=Endpoint.ACCOUNT,
                api_id=ApiId.BALANCE,
                body={},
            )


# ============================================================
# Broker 메타
# ============================================================

class TestBrokerMeta:
    def test_account_number_masked(self):
        broker = Broker(
            app_key="ak", app_secret="sk",
            account_no="1234567890", is_mock=True,
        )
        assert broker.account_no == "1234****90"
        assert broker.is_mock is True

    def test_invalid_account_no_rejected(self):
        with pytest.raises(ValueError, match="10 digits"):
            Broker(
                app_key="ak", app_secret="sk",
                account_no="123",
            )


# ============================================================
# Broker 응답 파서
# ============================================================

class TestBrokerParsers:
    def _make_broker(self):
        return Broker(
            app_key="ak",
            app_secret="sk",
            account_no="1234567890",
            is_mock=True,
        )

    def test_parse_balance(self):
        broker = self._make_broker()
        data = {
            "prsm_dpst_aset_amt": "5000000",
            "tot_evlt_amt": "7000000",
            "tot_evlt_pl": "200000",
            "prft_rt": "2.5",
        }
        balance = broker._parse_balance(data)
        assert balance.cash == Decimal("5000000")
        assert balance.total_equity == Decimal("7000000")
        assert balance.total_pnl == Decimal("200000")
        assert balance.pnl_ratio == Decimal("0.025")

    def test_parse_positions_filters_zero_quantity(self):
        broker = self._make_broker()
        data = {
            "stk_acnt_evlt_prst": [
                {
                    "stk_cd": "005930",
                    "rmnd_qty": "10",
                    "trde_able_qty": "10",
                    "pur_pric": "70000",
                    "cur_prc": "72000",
                    "evlt_amt": "720000",
                    "rlzt_pl": "0",
                },
                {
                    "stk_cd": "000660",
                    "rmnd_qty": "0",
                    "pur_pric": "100000",
                    "cur_prc": "110000",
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
            "cur_prc": "70000",
            "bid_pric_1": "69900",
            "ask_pric_1": "70100",
            "bid_qty_1": "1000",
            "ask_qty_1": "1500",
            "trde_qty": "1234567",
            "open_pric": "69500",
            "high_pric": "70500",
            "low_pric": "69000",
            "base_pric": "69200",
        }
        quote = broker._parse_quote("005930", data)
        assert quote.symbol == "005930"
        assert quote.last == Decimal("70000")
        assert quote.spread == Decimal("200")

    def test_parse_bars_filters_invalid(self):
        broker = self._make_broker()
        data = {
            "stk_chart": [
                {
                    "dt": "20260514",
                    "open_pric": "69000",
                    "high_pric": "70500",
                    "low_pric": "68500",
                    "close_pric": "70000",
                    "trde_qty": "5000000",
                },
                {
                    "dt": "20260513",
                    "open_pric": "68500",
                    "high_pric": "69500",
                    "low_pric": "68000",
                    "close_pric": "69000",
                    "trde_qty": "4500000",
                },
                {
                    "dt": "INVALID",
                    "open_pric": "1", "high_pric": "1",
                    "low_pric": "1", "close_pric": "1", "trde_qty": "0",
                },
            ],
        }
        bars = broker._parse_bars("005930", "D", data)
        assert len(bars) == 2
        assert bars[0].timestamp < bars[1].timestamp

    def test_parse_open_orders(self):
        broker = self._make_broker()
        data = {
            "oso": [
                {
                    "ord_no": "ORD-1001",
                    "stk_cd": "005930",
                    "ord_qty": "10",
                    "cntr_qty": "0",
                    "ord_uv": "70000",
                    "trde_tp": "00",  # 지정가 DAY
                    "ord_stt": "접수",
                    "io_tp_nm": "매수",
                },
                {
                    "ord_no": "",  # 무효 — 필터링
                    "stk_cd": "000660",
                    "ord_qty": "5",
                },
            ],
        }
        orders = broker._parse_open_orders(data)
        assert len(orders) == 1
        assert orders[0].broker_order_id == "ORD-1001"
        assert orders[0].side == OrderSide.BUY
        assert orders[0].quantity == 10
        assert orders[0].remaining_quantity == 10
        assert orders[0].order_type == OrderType.LIMIT
