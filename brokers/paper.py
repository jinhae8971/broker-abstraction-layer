"""
PaperBroker
===========

메모리 기반 모의 broker 구현체.

용도:
    1. BrokerInterface 적합성 검증 (참조 구현)
    2. 단위 테스트 더블
    3. 백테스트·페이퍼 트레이딩

특징:
    - 외부 API 호출 없음
    - 시세는 inject_quote()로 주입
    - 즉시 체결 모델: 시장가는 즉시, 지정가는 시세가 통과할 때 체결
    - 동시성 안전 (asyncio.Lock 사용)
"""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import AsyncIterator, Optional

from brokers.exceptions import (
    InsufficientFundsError,
    InvalidOrderError,
    OrderNotFoundError,
    SymbolNotFoundError,
)
from brokers.interface import BrokerInterface
from brokers.models import (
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


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PaperBroker(BrokerInterface):
    """인메모리 모의 broker.

    Args:
        initial_cash: 초기 예수금.
        commission_rate: 수수료율 (체결금액 대비, 매수/매도 모두 적용).
        tax_rate: 거래세율 (매도 시에만 적용).
    """

    def __init__(
        self,
        initial_cash: Decimal = Decimal("100000000"),  # 1억
        commission_rate: Decimal = Decimal("0.00015"),  # 0.015%
        tax_rate: Decimal = Decimal("0.0023"),          # 0.23% (KOSPI 매도)
        account_no: str = "PAPER-0000-0000",
    ) -> None:
        self._cash = initial_cash
        self._initial_cash = initial_cash
        self._commission_rate = commission_rate
        self._tax_rate = tax_rate
        self._account_no = account_no

        self._positions: dict[str, Position] = {}
        self._orders: dict[str, Order] = {}                # broker_order_id -> Order
        self._idempotency: dict[str, str] = {}             # client_order_id -> broker_order_id
        self._trades: list[Trade] = []
        self._quotes: dict[str, Quote] = {}                # 마지막 주입 시세

        self._lock = asyncio.Lock()
        self._connected = False

        # 실시간 스트림 큐
        self._quote_subscribers: list[asyncio.Queue[Quote]] = []
        self._trade_subscribers: list[asyncio.Queue[Trade]] = []
        self._order_subscribers: list[asyncio.Queue[Order]] = []

    # ============================================================
    # 메타 정보
    # ============================================================

    @property
    def broker_name(self) -> str:
        return "paper"

    @property
    def is_mock(self) -> bool:
        return True

    @property
    def account_no(self) -> str:
        return self._account_no

    # ============================================================
    # 생명주기
    # ============================================================

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health_check(self) -> bool:
        return self._connected

    # ============================================================
    # 시세 주입 (테스트·백테스트 진입점)
    # ============================================================

    async def inject_quote(self, quote: Quote) -> None:
        """외부 시세를 broker에 주입한다.

        본 호출이 트리거가 되어:
            1. 마지막 시세 갱신
            2. 미체결 지정가 주문의 체결 조건 검사
            3. 포지션의 current_price 갱신
            4. 구독자에게 quote 발행
        """
        async with self._lock:
            self._quotes[quote.symbol] = quote
            await self._match_resting_orders(quote)
            self._mark_positions_to_market(quote)

        for q in self._quote_subscribers:
            q.put_nowait(quote)

    # ============================================================
    # 계좌
    # ============================================================

    async def get_balance(self) -> Balance:
        async with self._lock:
            market_value = sum(
                (p.market_value for p in self._positions.values()),
                Decimal(0),
            )
            cost_basis = sum(
                (p.cost_basis for p in self._positions.values()),
                Decimal(0),
            )
            total_equity = self._cash + market_value
            total_pnl = total_equity - self._initial_cash
            pnl_ratio = (
                total_pnl / self._initial_cash
                if self._initial_cash > 0
                else Decimal(0)
            )
            return Balance(
                cash=self._cash,
                available_cash=self._cash,
                total_equity=total_equity,
                buying_power=self._cash,
                total_pnl=total_pnl,
                pnl_ratio=pnl_ratio,
                timestamp=_utcnow(),
            )

    async def get_positions(self) -> list[Position]:
        async with self._lock:
            return [p for p in self._positions.values() if p.quantity > 0]

    async def get_position(self, symbol: str) -> Optional[Position]:
        async with self._lock:
            pos = self._positions.get(symbol)
            return pos if pos and pos.quantity > 0 else None

    # ============================================================
    # 시세
    # ============================================================

    async def get_quote(self, symbol: str) -> Quote:
        async with self._lock:
            if symbol not in self._quotes:
                raise SymbolNotFoundError(
                    f"No quote injected for {symbol}",
                    broker_code="PAPER_NO_QUOTE",
                )
            return self._quotes[symbol]

    async def get_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        async with self._lock:
            return {s: self._quotes[s] for s in symbols if s in self._quotes}

    async def get_ohlcv(
        self,
        symbol: str,
        interval: str,
        count: int = 100,
        end: Optional[datetime] = None,
    ) -> list[Bar]:
        # PaperBroker는 OHLCV 히스토리를 보유하지 않음.
        # 백테스트에서는 별도 데이터 소스를 사용.
        raise NotImplementedError(
            "PaperBroker does not provide historical OHLCV. "
            "Use a dedicated market data source for backtesting."
        )

    # ============================================================
    # 주문
    # ============================================================

    async def place_order(self, request: OrderRequest) -> Order:
        async with self._lock:
            # 1) 멱등성 체크
            if request.client_order_id in self._idempotency:
                existing_id = self._idempotency[request.client_order_id]
                return self._orders[existing_id]

            # 2) 시세 확인
            quote = self._quotes.get(request.symbol)
            if quote is None:
                raise SymbolNotFoundError(
                    f"No quote available for {request.symbol}",
                )

            # 3) 매수가능금액 검증 (매수만)
            if request.side == OrderSide.BUY:
                est_price = (
                    request.price if request.order_type == OrderType.LIMIT
                    else quote.ask
                )
                required = est_price * Decimal(request.quantity)
                required_with_commission = required * (Decimal(1) + self._commission_rate)
                if required_with_commission > self._cash:
                    raise InsufficientFundsError(
                        f"required={required_with_commission}, cash={self._cash}",
                    )
            else:
                pos = self._positions.get(request.symbol)
                if pos is None or pos.available_quantity < request.quantity:
                    raise InsufficientFundsError(
                        f"insufficient position for sell: "
                        f"requested={request.quantity}, "
                        f"available={pos.available_quantity if pos else 0}",
                    )

            # 4) 주문 생성
            broker_order_id = f"P{uuid.uuid4().hex[:12].upper()}"
            now = _utcnow()
            order = Order(
                broker_order_id=broker_order_id,
                client_order_id=request.client_order_id,
                symbol=request.symbol,
                side=request.side,
                order_type=request.order_type,
                time_in_force=request.time_in_force,
                quantity=request.quantity,
                price=request.price,
                filled_quantity=0,
                avg_fill_price=None,
                status=OrderStatus.ACCEPTED,
                submitted_at=now,
                updated_at=now,
            )
            self._orders[broker_order_id] = order
            self._idempotency[request.client_order_id] = broker_order_id

            # 5) 시장가는 즉시 체결, 지정가는 시세 통과 시 체결
            if request.order_type == OrderType.MARKET:
                fill_price = quote.ask if request.side == OrderSide.BUY else quote.bid
                order = await self._fill_order(order, fill_price, order.quantity)

            await self._notify_order(order)
            return order

    async def cancel_order(self, broker_order_id: str) -> Order:
        async with self._lock:
            order = self._orders.get(broker_order_id)
            if order is None:
                raise OrderNotFoundError(broker_order_id)
            if order.is_terminal:
                raise InvalidOrderError(
                    f"cannot cancel terminal order: status={order.status.value}",
                )
            cancelled = Order(
                broker_order_id=order.broker_order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                order_type=order.order_type,
                time_in_force=order.time_in_force,
                quantity=order.quantity,
                price=order.price,
                filled_quantity=order.filled_quantity,
                avg_fill_price=order.avg_fill_price,
                status=OrderStatus.CANCELLED,
                submitted_at=order.submitted_at,
                updated_at=_utcnow(),
            )
            self._orders[broker_order_id] = cancelled

            # 매수 주문 취소 시 예약된 cash는 매수 시점에 차감하지 않았으므로 환원 불필요
            await self._notify_order(cancelled)
            return cancelled

    async def modify_order(
        self,
        broker_order_id: str,
        *,
        new_price: Optional[Decimal] = None,
        new_quantity: Optional[int] = None,
    ) -> Order:
        async with self._lock:
            order = self._orders.get(broker_order_id)
            if order is None:
                raise OrderNotFoundError(broker_order_id)
            if order.is_terminal:
                raise InvalidOrderError("cannot modify terminal order")
            if order.order_type == OrderType.MARKET:
                raise InvalidOrderError("cannot modify MARKET order")
            if new_price is None and new_quantity is None:
                raise InvalidOrderError("at least one of new_price/new_quantity required")

            qty = new_quantity if new_quantity is not None else order.quantity
            if qty < order.filled_quantity:
                raise InvalidOrderError(
                    f"new_quantity({qty}) < filled_quantity({order.filled_quantity})"
                )

            modified = Order(
                broker_order_id=order.broker_order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                order_type=order.order_type,
                time_in_force=order.time_in_force,
                quantity=qty,
                price=new_price if new_price is not None else order.price,
                filled_quantity=order.filled_quantity,
                avg_fill_price=order.avg_fill_price,
                status=order.status,
                submitted_at=order.submitted_at,
                updated_at=_utcnow(),
            )
            self._orders[broker_order_id] = modified
            await self._notify_order(modified)
            return modified

    async def get_order(self, broker_order_id: str) -> Order:
        async with self._lock:
            order = self._orders.get(broker_order_id)
            if order is None:
                raise OrderNotFoundError(broker_order_id)
            return order

    async def get_open_orders(self, symbol: Optional[str] = None) -> list[Order]:
        async with self._lock:
            return [
                o for o in self._orders.values()
                if o.is_active and (symbol is None or o.symbol == symbol)
            ]

    async def get_orders(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Order]:
        async with self._lock:
            return [
                o for o in self._orders.values()
                if start <= o.submitted_at <= end
                and (symbol is None or o.symbol == symbol)
            ]

    async def get_trades(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Trade]:
        async with self._lock:
            return [
                t for t in self._trades
                if start <= t.timestamp <= end
                and (symbol is None or t.symbol == symbol)
            ]

    # ============================================================
    # 실시간 스트림
    # ============================================================

    async def stream_quotes(
        self,
        symbols: list[str],
    ) -> AsyncIterator[Quote]:
        queue: asyncio.Queue[Quote] = asyncio.Queue(maxsize=1000)
        self._quote_subscribers.append(queue)
        try:
            while True:
                quote = await queue.get()
                if quote.symbol in symbols:
                    yield quote
        finally:
            self._quote_subscribers.remove(queue)

    async def stream_trades(self) -> AsyncIterator[Trade]:
        queue: asyncio.Queue[Trade] = asyncio.Queue(maxsize=1000)
        self._trade_subscribers.append(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._trade_subscribers.remove(queue)

    async def stream_orders(self) -> AsyncIterator[Order]:
        queue: asyncio.Queue[Order] = asyncio.Queue(maxsize=1000)
        self._order_subscribers.append(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._order_subscribers.remove(queue)

    # ============================================================
    # 내부: 체결 엔진
    # ============================================================

    async def _match_resting_orders(self, quote: Quote) -> None:
        """주입된 시세로 미체결 지정가 주문 매칭."""
        active_orders = [
            o for o in self._orders.values()
            if o.is_active and o.symbol == quote.symbol
            and o.order_type == OrderType.LIMIT
        ]
        for order in active_orders:
            assert order.price is not None
            # 매수: 시세 ask가 지정가 이하면 체결
            # 매도: 시세 bid가 지정가 이상이면 체결
            should_fill = (
                (order.side == OrderSide.BUY and quote.ask <= order.price) or
                (order.side == OrderSide.SELL and quote.bid >= order.price)
            )
            if should_fill:
                fill_price = order.price  # 지정가 체결
                remaining = order.quantity - order.filled_quantity
                updated = await self._fill_order(order, fill_price, remaining)
                await self._notify_order(updated)

    async def _fill_order(
        self,
        order: Order,
        fill_price: Decimal,
        fill_qty: int,
    ) -> Order:
        """체결 처리. self._lock 보유 상태에서 호출."""
        gross = fill_price * Decimal(fill_qty)
        commission = (gross * self._commission_rate).quantize(Decimal("0.01"))
        tax = (
            (gross * self._tax_rate).quantize(Decimal("0.01"))
            if order.side == OrderSide.SELL
            else Decimal(0)
        )

        # 현금·포지션 갱신
        if order.side == OrderSide.BUY:
            self._cash -= (gross + commission)
            self._update_position_buy(order.symbol, fill_qty, fill_price, fill_price)
        else:
            self._cash += (gross - commission - tax)
            self._update_position_sell(order.symbol, fill_qty, fill_price)

        # 주문 상태 갱신
        new_filled = order.filled_quantity + fill_qty
        prev_avg = order.avg_fill_price or Decimal(0)
        prev_qty = order.filled_quantity
        new_avg = (
            (prev_avg * Decimal(prev_qty) + fill_price * Decimal(fill_qty))
            / Decimal(new_filled)
        )
        new_status = (
            OrderStatus.FILLED if new_filled == order.quantity
            else OrderStatus.PARTIALLY_FILLED
        )

        updated_order = Order(
            broker_order_id=order.broker_order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            order_type=order.order_type,
            time_in_force=order.time_in_force,
            quantity=order.quantity,
            price=order.price,
            filled_quantity=new_filled,
            avg_fill_price=new_avg,
            status=new_status,
            submitted_at=order.submitted_at,
            updated_at=_utcnow(),
        )
        self._orders[order.broker_order_id] = updated_order

        # Trade 기록
        trade = Trade(
            trade_id=f"T{uuid.uuid4().hex[:12].upper()}",
            broker_order_id=order.broker_order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=fill_qty,
            price=fill_price,
            commission=commission,
            tax=tax,
            timestamp=_utcnow(),
        )
        self._trades.append(trade)
        for q in self._trade_subscribers:
            q.put_nowait(trade)

        return updated_order

    def _update_position_buy(
        self,
        symbol: str,
        qty: int,
        fill_price: Decimal,
        current_price: Decimal,
    ) -> None:
        existing = self._positions.get(symbol)
        if existing is None:
            new_qty = qty
            new_avg = fill_price
            realized = Decimal(0)
        else:
            new_qty = existing.quantity + qty
            new_avg = (
                (existing.avg_price * Decimal(existing.quantity) +
                 fill_price * Decimal(qty))
                / Decimal(new_qty)
            )
            realized = existing.realized_pnl

        cost_basis = new_avg * Decimal(new_qty)
        market_value = current_price * Decimal(new_qty)
        unrealized = market_value - cost_basis
        unrealized_ratio = (
            unrealized / cost_basis if cost_basis > 0 else Decimal(0)
        )

        self._positions[symbol] = Position(
            symbol=symbol,
            quantity=new_qty,
            available_quantity=new_qty,
            avg_price=new_avg,
            current_price=current_price,
            market_value=market_value,
            cost_basis=cost_basis,
            unrealized_pnl=unrealized,
            unrealized_pnl_ratio=unrealized_ratio,
            realized_pnl=realized,
        )

    def _update_position_sell(
        self,
        symbol: str,
        qty: int,
        fill_price: Decimal,
    ) -> None:
        existing = self._positions.get(symbol)
        if existing is None or existing.quantity < qty:
            raise InvalidOrderError(f"insufficient position for {symbol}")

        new_qty = existing.quantity - qty
        realized_delta = (fill_price - existing.avg_price) * Decimal(qty)
        new_realized = existing.realized_pnl + realized_delta

        if new_qty == 0:
            # 전량 매도 → 포지션 청산하되 realized_pnl 기록 보존을 위해 유지
            self._positions[symbol] = Position(
                symbol=symbol,
                quantity=0,
                available_quantity=0,
                avg_price=Decimal(0),
                current_price=fill_price,
                market_value=Decimal(0),
                cost_basis=Decimal(0),
                unrealized_pnl=Decimal(0),
                unrealized_pnl_ratio=Decimal(0),
                realized_pnl=new_realized,
            )
        else:
            cost_basis = existing.avg_price * Decimal(new_qty)
            market_value = fill_price * Decimal(new_qty)
            unrealized = market_value - cost_basis
            unrealized_ratio = (
                unrealized / cost_basis if cost_basis > 0 else Decimal(0)
            )
            self._positions[symbol] = Position(
                symbol=symbol,
                quantity=new_qty,
                available_quantity=new_qty,
                avg_price=existing.avg_price,
                current_price=fill_price,
                market_value=market_value,
                cost_basis=cost_basis,
                unrealized_pnl=unrealized,
                unrealized_pnl_ratio=unrealized_ratio,
                realized_pnl=new_realized,
            )

    def _mark_positions_to_market(self, quote: Quote) -> None:
        """시세 주입 시 해당 종목 포지션의 평가 갱신."""
        pos = self._positions.get(quote.symbol)
        if pos is None or pos.quantity == 0:
            return
        market_value = quote.last * Decimal(pos.quantity)
        unrealized = market_value - pos.cost_basis
        unrealized_ratio = (
            unrealized / pos.cost_basis if pos.cost_basis > 0 else Decimal(0)
        )
        self._positions[quote.symbol] = Position(
            symbol=pos.symbol,
            quantity=pos.quantity,
            available_quantity=pos.available_quantity,
            avg_price=pos.avg_price,
            current_price=quote.last,
            market_value=market_value,
            cost_basis=pos.cost_basis,
            unrealized_pnl=unrealized,
            unrealized_pnl_ratio=unrealized_ratio,
            realized_pnl=pos.realized_pnl,
        )

    async def _notify_order(self, order: Order) -> None:
        for q in self._order_subscribers:
            q.put_nowait(order)
