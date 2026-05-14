"""
도메인 모델 invariant 테스트
============================

frozen, slots, Decimal, tz-aware 강제를 검증.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from kiwoom import (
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


NOW_UTC = datetime.now(timezone.utc)


class TestQuote:
    def _make(self, **overrides):
        defaults = dict(
            symbol="005930",
            last=Decimal("70000"),
            bid=Decimal("69900"),
            ask=Decimal("70100"),
            bid_size=1000,
            ask_size=1500,
            volume=1_234_567,
            open=Decimal("69500"),
            high=Decimal("70500"),
            low=Decimal("69000"),
            prev_close=Decimal("69200"),
            timestamp=NOW_UTC,
        )
        defaults.update(overrides)
        return Quote(**defaults)

    def test_basic_construction(self):
        q = self._make()
        assert q.symbol == "005930"
        assert q.last == Decimal("70000")

    def test_immutable(self):
        q = self._make()
        with pytest.raises(FrozenInstanceError):
            q.last = Decimal("80000")  # type: ignore

    def test_spread(self):
        q = self._make()
        assert q.spread == Decimal("200")

    def test_mid(self):
        q = self._make()
        assert q.mid == Decimal("70000")

    def test_change_ratio(self):
        q = self._make()
        # (70000 - 69200) / 69200
        assert q.change_ratio == Decimal("800") / Decimal("69200")

    def test_naive_datetime_rejected(self):
        with pytest.raises(ValueError, match="tz-aware"):
            self._make(timestamp=datetime.now())

    def test_negative_last_rejected(self):
        with pytest.raises(ValueError, match="negative"):
            self._make(last=Decimal("-100"))


class TestBar:
    def _make(self, **overrides):
        defaults = dict(
            symbol="005930",
            timestamp=NOW_UTC,
            open=Decimal("69500"),
            high=Decimal("70500"),
            low=Decimal("69000"),
            close=Decimal("70000"),
            volume=1_000_000,
            interval="D",
        )
        defaults.update(overrides)
        return Bar(**defaults)

    def test_basic(self):
        b = self._make()
        assert b.symbol == "005930"
        assert b.interval == "D"

    def test_high_lower_than_low_rejected(self):
        with pytest.raises(ValueError, match="high"):
            self._make(high=Decimal("100"), low=Decimal("200"))

    def test_open_outside_range_rejected(self):
        with pytest.raises(ValueError, match="open"):
            self._make(open=Decimal("50"))

    def test_close_outside_range_rejected(self):
        with pytest.raises(ValueError, match="close"):
            self._make(close=Decimal("99999"))


class TestPosition:
    def _make(self, **overrides):
        defaults = dict(
            symbol="005930",
            quantity=10,
            available_quantity=10,
            avg_price=Decimal("70000"),
            current_price=Decimal("72000"),
            market_value=Decimal("720000"),
            cost_basis=Decimal("700000"),
            unrealized_pnl=Decimal("20000"),
            unrealized_pnl_ratio=Decimal("0.0286"),
        )
        defaults.update(overrides)
        return Position(**defaults)

    def test_basic(self):
        p = self._make()
        assert p.quantity == 10

    def test_available_exceeds_total_rejected(self):
        with pytest.raises(ValueError, match="available_quantity"):
            self._make(quantity=5, available_quantity=10)

    def test_negative_quantity_rejected(self):
        with pytest.raises(ValueError):
            self._make(quantity=-1)


class TestBalance:
    def test_basic(self):
        b = Balance(
            cash=Decimal("5000000"),
            available_cash=Decimal("5000000"),
            total_equity=Decimal("7000000"),
            buying_power=Decimal("5000000"),
            total_pnl=Decimal("200000"),
            pnl_ratio=Decimal("0.0294"),
            timestamp=NOW_UTC,
        )
        assert b.total_equity == Decimal("7000000")

    def test_naive_datetime_rejected(self):
        with pytest.raises(ValueError, match="tz-aware"):
            Balance(
                cash=Decimal(0),
                available_cash=Decimal(0),
                total_equity=Decimal(0),
                buying_power=Decimal(0),
                total_pnl=Decimal(0),
                pnl_ratio=Decimal(0),
                timestamp=datetime.now(),  # naive
            )


class TestOrderRequest:
    def test_market_order_must_have_no_price(self):
        with pytest.raises(ValueError, match="MARKET"):
            OrderRequest(
                client_order_id="x",
                symbol="005930",
                side=OrderSide.BUY,
                quantity=10,
                order_type=OrderType.MARKET,
                price=Decimal("70000"),
            )

    def test_limit_order_requires_price(self):
        with pytest.raises(ValueError, match="positive price"):
            OrderRequest(
                client_order_id="x",
                symbol="005930",
                side=OrderSide.BUY,
                quantity=10,
                order_type=OrderType.LIMIT,
                price=None,
            )

    def test_empty_client_order_id_rejected(self):
        with pytest.raises(ValueError, match="client_order_id"):
            OrderRequest(
                client_order_id="",
                symbol="005930",
                side=OrderSide.BUY,
                quantity=10,
                order_type=OrderType.MARKET,
            )

    def test_zero_quantity_rejected(self):
        with pytest.raises(ValueError, match="quantity"):
            OrderRequest(
                client_order_id="x",
                symbol="005930",
                side=OrderSide.BUY,
                quantity=0,
                order_type=OrderType.MARKET,
            )

    def test_valid_market_order(self):
        req = OrderRequest(
            client_order_id="strat1-005930-1",
            symbol="005930",
            side=OrderSide.BUY,
            quantity=10,
            order_type=OrderType.MARKET,
        )
        assert req.price is None

    def test_valid_limit_order(self):
        req = OrderRequest(
            client_order_id="strat1-005930-1",
            symbol="005930",
            side=OrderSide.SELL,
            quantity=5,
            order_type=OrderType.LIMIT,
            price=Decimal("70000"),
        )
        assert req.price == Decimal("70000")


class TestOrder:
    def _make(self, **overrides):
        defaults = dict(
            broker_order_id="ORD-123",
            client_order_id="strat1-005930-1",
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            time_in_force=TimeInForce.DAY,
            quantity=10,
            price=Decimal("70000"),
            filled_quantity=0,
            avg_fill_price=None,
            status=OrderStatus.SUBMITTED,
            submitted_at=NOW_UTC,
            updated_at=NOW_UTC,
        )
        defaults.update(overrides)
        return Order(**defaults)

    def test_remaining_quantity(self):
        o = self._make(quantity=10, filled_quantity=3)
        assert o.remaining_quantity == 7

    def test_is_terminal(self):
        assert self._make(status=OrderStatus.FILLED).is_terminal
        assert self._make(status=OrderStatus.CANCELLED).is_terminal
        assert not self._make(status=OrderStatus.ACCEPTED).is_terminal

    def test_is_open(self):
        assert self._make(status=OrderStatus.PARTIALLY_FILLED).is_open
        assert not self._make(status=OrderStatus.FILLED).is_open

    def test_filled_exceeds_quantity_rejected(self):
        with pytest.raises(ValueError, match="filled_quantity"):
            self._make(quantity=10, filled_quantity=11)


class TestTrade:
    def test_gross_and_net(self):
        buy = Trade(
            trade_id="T1",
            broker_order_id="ORD-1",
            symbol="005930",
            side=OrderSide.BUY,
            quantity=10,
            price=Decimal("70000"),
            commission=Decimal("100"),
            timestamp=NOW_UTC,
        )
        assert buy.gross_value == Decimal("700000")
        # 매수: 수수료 가산
        assert buy.net_value == Decimal("700100")

        sell = Trade(
            trade_id="T2",
            broker_order_id="ORD-2",
            symbol="005930",
            side=OrderSide.SELL,
            quantity=10,
            price=Decimal("72000"),
            commission=Decimal("100"),
            timestamp=NOW_UTC,
        )
        # 매도: 수수료 차감
        assert sell.net_value == Decimal("719900")
