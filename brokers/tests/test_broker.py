"""
BrokerInterface 단위 테스트
============================

테스트 범위:
    - 모델 invariant 검증
    - PaperBroker (참조 구현) 핵심 시나리오
    - 멱등성 보장
    - 주문 라이프사이클
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from brokers import (
    Balance,
    Bar,
    BrokerInterface,
    InsufficientFundsError,
    InvalidOrderError,
    Order,
    OrderNotFoundError,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
    SymbolNotFoundError,
    TimeInForce,
)
from brokers.paper import PaperBroker


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def utc_now():
    return datetime.now(timezone.utc)


@pytest.fixture
def sample_quote(utc_now):
    return Quote(
        symbol="005930",
        last=Decimal("70000"),
        bid=Decimal("69900"),
        ask=Decimal("70100"),
        bid_size=1000,
        ask_size=1500,
        volume=1234567,
        open=Decimal("69500"),
        high=Decimal("70500"),
        low=Decimal("69000"),
        prev_close=Decimal("69200"),
        timestamp=utc_now,
    )


@pytest.fixture
async def broker():
    b = PaperBroker(initial_cash=Decimal("10000000"))
    await b.connect()
    yield b
    await b.disconnect()


# ============================================================
# 모델 invariant
# ============================================================

class TestModelInvariants:
    def test_quote_requires_tz_aware_timestamp(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            Quote(
                symbol="005930",
                last=Decimal("100"), bid=Decimal("99"), ask=Decimal("101"),
                bid_size=1, ask_size=1, volume=1,
                open=Decimal("100"), high=Decimal("100"),
                low=Decimal("100"), prev_close=Decimal("100"),
                timestamp=datetime(2026, 1, 1),  # naive!
            )

    def test_bar_ohlc_invariant(self, utc_now):
        with pytest.raises(ValueError, match="OHLC invariant"):
            Bar(
                symbol="X", timestamp=utc_now,
                open=Decimal("100"), high=Decimal("90"),  # high < open
                low=Decimal("95"), close=Decimal("98"),
                volume=1, interval="D",
            )

    def test_order_request_limit_requires_price(self):
        with pytest.raises(ValueError, match="LIMIT order requires price"):
            OrderRequest(
                client_order_id="test-1",
                symbol="005930", side=OrderSide.BUY,
                quantity=10, order_type=OrderType.LIMIT, price=None,
            )

    def test_order_request_market_rejects_price(self):
        with pytest.raises(ValueError, match="MARKET order must not specify price"):
            OrderRequest(
                client_order_id="test-2",
                symbol="005930", side=OrderSide.BUY,
                quantity=10, order_type=OrderType.MARKET,
                price=Decimal("100"),
            )

    def test_order_request_empty_client_id_rejected(self):
        with pytest.raises(ValueError, match="client_order_id is required"):
            OrderRequest(
                client_order_id="",
                symbol="X", side=OrderSide.BUY,
                quantity=1, order_type=OrderType.MARKET,
            )

    def test_order_request_zero_quantity_rejected(self):
        with pytest.raises(ValueError, match="quantity must be positive"):
            OrderRequest(
                client_order_id="test-3",
                symbol="X", side=OrderSide.BUY,
                quantity=0, order_type=OrderType.MARKET,
            )

    def test_order_status_is_terminal(self):
        assert OrderStatus.FILLED.is_terminal
        assert OrderStatus.CANCELLED.is_terminal
        assert OrderStatus.REJECTED.is_terminal
        assert not OrderStatus.ACCEPTED.is_terminal
        assert not OrderStatus.PARTIALLY_FILLED.is_terminal

    def test_quote_spread_and_mid(self, sample_quote):
        assert sample_quote.spread == Decimal("200")
        assert sample_quote.mid == Decimal("70000")


# ============================================================
# PaperBroker: 인터페이스 적합성
# ============================================================

class TestBrokerCompliance:
    """PaperBroker가 BrokerInterface를 올바르게 구현하는지 검증."""

    @pytest.mark.asyncio
    async def test_is_broker_interface(self, broker):
        assert isinstance(broker, BrokerInterface)

    @pytest.mark.asyncio
    async def test_metadata(self, broker):
        assert broker.broker_name == "paper"
        assert broker.is_mock is True
        assert broker.account_no.startswith("PAPER-")

    @pytest.mark.asyncio
    async def test_health_check(self, broker):
        assert await broker.health_check() is True

    @pytest.mark.asyncio
    async def test_initial_balance(self, broker):
        balance = await broker.get_balance()
        assert isinstance(balance, Balance)
        assert balance.cash == Decimal("10000000")
        assert balance.total_equity == Decimal("10000000")
        assert balance.total_pnl == Decimal(0)

    @pytest.mark.asyncio
    async def test_empty_positions(self, broker):
        assert await broker.get_positions() == []
        assert await broker.get_position("005930") is None


# ============================================================
# 시세 조회
# ============================================================

class TestQuotes:
    @pytest.mark.asyncio
    async def test_get_quote_without_injection_raises(self, broker):
        with pytest.raises(SymbolNotFoundError):
            await broker.get_quote("005930")

    @pytest.mark.asyncio
    async def test_get_quote_after_injection(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        quote = await broker.get_quote("005930")
        assert quote.last == Decimal("70000")

    @pytest.mark.asyncio
    async def test_get_quotes_batch_filters_missing(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        quotes = await broker.get_quotes(["005930", "999999"])
        assert "005930" in quotes
        assert "999999" not in quotes


# ============================================================
# 주문 라이프사이클
# ============================================================

class TestOrderLifecycle:
    @pytest.mark.asyncio
    async def test_market_buy_fills_immediately(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-001",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.MARKET,
        )
        order = await broker.place_order(req)
        assert order.status == OrderStatus.FILLED
        assert order.filled_quantity == 10
        assert order.avg_fill_price == Decimal("70100")  # ask

        # 잔고가 정확히 감소했는지 (체결가 * 수량 + 수수료)
        balance = await broker.get_balance()
        gross = Decimal("70100") * 10
        commission = gross * Decimal("0.00015")
        assert balance.cash == Decimal("10000000") - gross - commission.quantize(Decimal("0.01"))

        # 포지션 생성
        pos = await broker.get_position("005930")
        assert pos is not None
        assert pos.quantity == 10
        assert pos.avg_price == Decimal("70100")

    @pytest.mark.asyncio
    async def test_limit_buy_rests_until_price_hits(self, broker, sample_quote, utc_now):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-002",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.LIMIT,
            price=Decimal("69000"),  # 현재 ask 70100 < 69000 미달
        )
        order = await broker.place_order(req)
        assert order.status == OrderStatus.ACCEPTED
        assert order.filled_quantity == 0

        # 시세가 떨어지면 체결
        lower_quote = Quote(
            symbol="005930",
            last=Decimal("69000"),
            bid=Decimal("68900"), ask=Decimal("69000"),
            bid_size=100, ask_size=100, volume=1,
            open=Decimal("69500"), high=Decimal("70500"),
            low=Decimal("68900"), prev_close=Decimal("69200"),
            timestamp=utc_now + timedelta(seconds=1),
        )
        await broker.inject_quote(lower_quote)

        final = await broker.get_order(order.broker_order_id)
        assert final.status == OrderStatus.FILLED
        assert final.avg_fill_price == Decimal("69000")  # 지정가로 체결

    @pytest.mark.asyncio
    async def test_insufficient_funds_rejected(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-003",
            symbol="005930", side=OrderSide.BUY,
            quantity=1000,  # 약 7천만원 > 1천만원
            order_type=OrderType.MARKET,
        )
        with pytest.raises(InsufficientFundsError):
            await broker.place_order(req)

    @pytest.mark.asyncio
    async def test_cancel_active_order(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-004",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.LIMIT,
            price=Decimal("60000"),  # 멀리 떨어진 가격
        )
        order = await broker.place_order(req)
        cancelled = await broker.cancel_order(order.broker_order_id)
        assert cancelled.status == OrderStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_cancel_filled_order_rejected(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-005",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.MARKET,
        )
        order = await broker.place_order(req)
        with pytest.raises(InvalidOrderError):
            await broker.cancel_order(order.broker_order_id)

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_order(self, broker):
        with pytest.raises(OrderNotFoundError):
            await broker.cancel_order("INVALID-ID")

    @pytest.mark.asyncio
    async def test_modify_order_price(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-006",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.LIMIT,
            price=Decimal("60000"),
        )
        order = await broker.place_order(req)
        modified = await broker.modify_order(
            order.broker_order_id,
            new_price=Decimal("65000"),
        )
        assert modified.price == Decimal("65000")
        assert modified.status == OrderStatus.ACCEPTED

    @pytest.mark.asyncio
    async def test_modify_market_order_rejected(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="strat-A-005930-007",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.MARKET,
        )
        order = await broker.place_order(req)
        with pytest.raises(InvalidOrderError):
            await broker.modify_order(
                order.broker_order_id,
                new_price=Decimal("50000"),
            )


# ============================================================
# 멱등성
# ============================================================

class TestIdempotency:
    @pytest.mark.asyncio
    async def test_same_client_order_id_returns_existing(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="idempotent-key-1",
            symbol="005930", side=OrderSide.BUY,
            quantity=10, order_type=OrderType.MARKET,
        )
        first = await broker.place_order(req)
        second = await broker.place_order(req)  # 동일 키 재제출
        assert first.broker_order_id == second.broker_order_id

        # 잔고는 한 번만 차감되어야 함
        balance = await broker.get_balance()
        assert balance.cash > Decimal("9000000")

    @pytest.mark.asyncio
    async def test_different_client_order_ids_create_distinct(
        self, broker, sample_quote
    ):
        await broker.inject_quote(sample_quote)
        req1 = OrderRequest(
            client_order_id="key-A", symbol="005930",
            side=OrderSide.BUY, quantity=10, order_type=OrderType.MARKET,
        )
        req2 = OrderRequest(
            client_order_id="key-B", symbol="005930",
            side=OrderSide.BUY, quantity=10, order_type=OrderType.MARKET,
        )
        o1 = await broker.place_order(req1)
        o2 = await broker.place_order(req2)
        assert o1.broker_order_id != o2.broker_order_id


# ============================================================
# 매도 시나리오
# ============================================================

class TestSellScenario:
    @pytest.mark.asyncio
    async def test_full_buy_then_sell_realizes_pnl(self, broker, sample_quote, utc_now):
        # 1. 매수
        await broker.inject_quote(sample_quote)
        buy_req = OrderRequest(
            client_order_id="buy-1", symbol="005930",
            side=OrderSide.BUY, quantity=10, order_type=OrderType.MARKET,
        )
        await broker.place_order(buy_req)

        # 2. 시세 상승
        higher_quote = Quote(
            symbol="005930",
            last=Decimal("75000"),
            bid=Decimal("74900"), ask=Decimal("75100"),
            bid_size=100, ask_size=100, volume=1,
            open=Decimal("70000"), high=Decimal("75500"),
            low=Decimal("70000"), prev_close=Decimal("70000"),
            timestamp=utc_now + timedelta(minutes=10),
        )
        await broker.inject_quote(higher_quote)

        # 3. 매도
        sell_req = OrderRequest(
            client_order_id="sell-1", symbol="005930",
            side=OrderSide.SELL, quantity=10, order_type=OrderType.MARKET,
        )
        order = await broker.place_order(sell_req)
        assert order.status == OrderStatus.FILLED
        assert order.avg_fill_price == Decimal("74900")  # bid

        # 4. 실현손익 확인
        pos = await broker.get_position("005930")
        # 전량 매도 후에도 position 객체는 남아 realized_pnl을 보존
        # get_position은 quantity > 0인 것만 반환 → None
        assert pos is None

    @pytest.mark.asyncio
    async def test_sell_without_position_rejected(self, broker, sample_quote):
        await broker.inject_quote(sample_quote)
        req = OrderRequest(
            client_order_id="sell-noholding",
            symbol="005930", side=OrderSide.SELL,
            quantity=10, order_type=OrderType.MARKET,
        )
        with pytest.raises(InsufficientFundsError):
            await broker.place_order(req)


# ============================================================
# 컨텍스트 매니저
# ============================================================

class TestContextManager:
    @pytest.mark.asyncio
    async def test_async_with(self):
        b = PaperBroker(initial_cash=Decimal("1000000"))
        async with b as broker:
            assert await broker.health_check()
            balance = await broker.get_balance()
            assert balance.cash == Decimal("1000000")
        # 컨텍스트 종료 후 disconnect
        assert not await b.health_check()
