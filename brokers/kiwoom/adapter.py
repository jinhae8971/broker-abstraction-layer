"""
KiwoomBroker
============

키움 REST API 기반 BrokerInterface 구현.

상태: **스켈레톤 (v0.1.0)**
    - 인증·토큰 매니저 ✓
    - REST 클라이언트 + Rate Limiter ✓
    - 응답 파싱: 필드명은 키움 가이드 확정 후 보강 필요 (TODO 표기)
    - WebSocket 스트림: 별도 PR 예정

본 구현은 아키텍처와 호출 흐름을 확정하는 것을 목표로 한다.
실제 응답 필드명(예: 'cur_prc', 'tot_evlt_amt')은 키움 가이드를
openapi.kiwoom.com/guide에서 확인하여 _parse_*() 메서드에 반영해야 한다.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, AsyncIterator, Optional

from brokers.exceptions import (
    BrokerError,
    InvalidOrderError,
    OrderNotFoundError,
)
from brokers.interface import BrokerInterface
from brokers.kiwoom.auth import KiwoomTokenManager
from brokers.kiwoom.mappings import (
    ORDER_SIDE_TO_KIWOOM,
    decode_order_status,
    decode_order_type,
    encode_order_type,
)
from brokers.kiwoom.rest_client import KiwoomRestClient
from brokers.kiwoom.tr_codes import (
    INTERVAL_TO_API_ID,
    KiwoomApiId,
    KiwoomEndpoint,
)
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

logger = logging.getLogger(__name__)


def _to_decimal(value: Any, default: Decimal = Decimal(0)) -> Decimal:
    """키움 응답 필드를 Decimal로 안전 변환.

    키움은 문자열 숫자를 반환하는 경우가 많고, 부호/공백이 섞일 수 있다.
    """
    if value is None or value == "":
        return default
    try:
        s = str(value).strip().replace(",", "").replace("+", "")
        return Decimal(s)
    except (ValueError, ArithmeticError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        s = str(value).strip().replace(",", "").replace("+", "")
        return int(Decimal(s))
    except (ValueError, ArithmeticError):
        return default


class KiwoomBroker(BrokerInterface):
    """키움증권 REST API 어댑터.

    Args:
        app_key: 키움 발급 App Key.
        app_secret: 키움 발급 Secret Key.
        account_no: 계좌번호 (10자리, 하이픈 없음).
        is_mock: True면 모의투자.
        rate_limit: 초당 호출 한도.
    """

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        account_no: str,
        *,
        is_mock: bool = False,
        rate_limit: int = 5,
    ) -> None:
        if not account_no or len(account_no) != 10:
            raise ValueError("account_no must be 10 digits")

        self._account_no = account_no
        self._is_mock = is_mock

        self._token_mgr = KiwoomTokenManager(
            app_key=app_key,
            app_secret=app_secret,
            is_mock=is_mock,
        )
        self._client = KiwoomRestClient(
            token_mgr=self._token_mgr,
            rate_limit=rate_limit,
        )
        self._connected = False

        # 멱등성 in-memory 캐시 (운영 시 외부 store로 교체 권장)
        self._idempotency: dict[str, str] = {}

    # ============================================================
    # 메타 정보
    # ============================================================

    @property
    def broker_name(self) -> str:
        return "kiwoom"

    @property
    def is_mock(self) -> bool:
        return self._is_mock

    @property
    def account_no(self) -> str:
        # 보안: 가운데 4자리 마스킹
        if len(self._account_no) >= 10:
            return f"{self._account_no[:4]}****{self._account_no[-2:]}"
        return self._account_no

    @property
    def _raw_account_no(self) -> str:
        """API 호출용 원본 계좌번호. 내부 전용."""
        return self._account_no

    # ============================================================
    # 생명주기
    # ============================================================

    async def connect(self) -> None:
        if self._connected:
            return
        # 토큰 사전 발급으로 연결 검증
        await self._token_mgr.get_token()
        self._connected = True
        logger.info(
            "KiwoomBroker connected (mock=%s, account=%s)",
            self._is_mock,
            self.account_no,
        )

    async def disconnect(self) -> None:
        if not self._connected:
            return
        try:
            await self._token_mgr.revoke()
        finally:
            await self._client.close()
            await self._token_mgr.close()
            self._connected = False

    async def health_check(self) -> bool:
        try:
            return self._token_mgr.is_valid() and self._connected
        except Exception:
            return False

    # ============================================================
    # 계좌
    # ============================================================

    async def get_balance(self) -> Balance:
        """계좌평가잔고 조회 (kt00018)."""
        data = await self._client.request(
            endpoint=KiwoomEndpoint.ACCOUNT,
            api_id=KiwoomApiId.BALANCE,
            body={
                "qry_tp": "1",          # 조회구분 (가이드 확인 필요)
                "dmst_stex_tp": "KRX",  # 거래소
            },
        )
        return self._parse_balance(data)

    async def get_positions(self) -> list[Position]:
        """잔고 조회 응답에서 포지션 리스트 추출."""
        data = await self._client.request(
            endpoint=KiwoomEndpoint.ACCOUNT,
            api_id=KiwoomApiId.BALANCE,
            body={"qry_tp": "1", "dmst_stex_tp": "KRX"},
        )
        return self._parse_positions(data)

    async def get_position(self, symbol: str) -> Optional[Position]:
        positions = await self.get_positions()
        for p in positions:
            if p.symbol == symbol and p.quantity > 0:
                return p
        return None

    # ============================================================
    # 시세
    # ============================================================

    async def get_quote(self, symbol: str) -> Quote:
        """주식 기본정보 조회 (ka10001)."""
        data = await self._client.request(
            endpoint=KiwoomEndpoint.STOCK_INFO,
            api_id=KiwoomApiId.STOCK_BASIC_INFO,
            body={"stk_cd": symbol},
        )
        return self._parse_quote(symbol, data)

    async def get_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        """다중 종목 — 키움은 배치 API 미지원이라 동시 호출."""
        import asyncio
        results = await asyncio.gather(
            *[self.get_quote(s) for s in symbols],
            return_exceptions=True,
        )
        out: dict[str, Quote] = {}
        for sym, res in zip(symbols, results):
            if isinstance(res, Quote):
                out[sym] = res
            else:
                logger.debug("Skipping symbol %s: %r", sym, res)
        return out

    async def get_ohlcv(
        self,
        symbol: str,
        interval: str,
        count: int = 100,
        end: Optional[datetime] = None,
    ) -> list[Bar]:
        """일/분봉 조회."""
        if interval not in INTERVAL_TO_API_ID:
            raise InvalidOrderError(f"Unsupported interval: {interval}")
        api_id = INTERVAL_TO_API_ID[interval]

        body: dict[str, Any] = {
            "stk_cd": symbol,
            "upd_stkpc_tp": "1",  # 수정주가 여부
        }
        # 분봉인 경우 tic_scope 지정
        if api_id == KiwoomApiId.MINUTE_CHART:
            body["tic_scope"] = interval.replace("m", "").replace("h", "60")
        if end:
            body["base_dt"] = end.strftime("%Y%m%d")

        data = await self._client.request(
            endpoint=KiwoomEndpoint.CHART,
            api_id=api_id,
            body=body,
        )
        bars = self._parse_bars(symbol, interval, data)
        return bars[-count:] if len(bars) > count else bars

    # ============================================================
    # 주문
    # ============================================================

    async def place_order(self, request: OrderRequest) -> Order:
        # 멱등성 체크
        cached_id = self._idempotency.get(request.client_order_id)
        if cached_id:
            return await self.get_order(cached_id)

        api_id = (
            KiwoomApiId.ORDER_BUY
            if request.side == OrderSide.BUY
            else KiwoomApiId.ORDER_SELL
        )
        order_type_code = encode_order_type(
            request.order_type, request.time_in_force
        )

        body = {
            "dmst_stex_tp": "KRX",
            "stk_cd": request.symbol,
            "ord_qty": str(request.quantity),
            "ord_uv": str(request.price) if request.price else "",
            "trde_tp": order_type_code,
            # 정정/취소용 원주문번호는 별도 메서드에서 설정
            "cond_uv": "",
        }

        data = await self._client.request(
            endpoint=KiwoomEndpoint.ORDER,
            api_id=api_id,
            body=body,
        )
        order = self._parse_order_response(request, data)
        self._idempotency[request.client_order_id] = order.broker_order_id
        return order

    async def cancel_order(self, broker_order_id: str) -> Order:
        # 원주문 정보 조회 (수량/종목 필요)
        original = await self.get_order(broker_order_id)
        if original.is_terminal:
            raise InvalidOrderError(
                f"cannot cancel terminal order: {original.status.value}"
            )

        body = {
            "dmst_stex_tp": "KRX",
            "orig_ord_no": broker_order_id,
            "stk_cd": original.symbol,
            "mdfy_qty": str(original.remaining_quantity),
        }
        data = await self._client.request(
            endpoint=KiwoomEndpoint.ORDER,
            api_id=KiwoomApiId.ORDER_CANCEL,
            body=body,
        )
        # 취소 응답을 기반으로 최신 상태 재조회
        _ = data  # 응답에 새 주문번호가 부여될 수 있음
        return await self.get_order(broker_order_id)

    async def modify_order(
        self,
        broker_order_id: str,
        *,
        new_price: Optional[Decimal] = None,
        new_quantity: Optional[int] = None,
    ) -> Order:
        if new_price is None and new_quantity is None:
            raise InvalidOrderError(
                "at least one of new_price/new_quantity required"
            )
        original = await self.get_order(broker_order_id)
        if original.is_terminal:
            raise InvalidOrderError("cannot modify terminal order")
        if original.order_type == OrderType.MARKET:
            raise InvalidOrderError("cannot modify MARKET order")

        body = {
            "dmst_stex_tp": "KRX",
            "orig_ord_no": broker_order_id,
            "stk_cd": original.symbol,
            "mdfy_qty": str(new_quantity if new_quantity else original.quantity),
            "mdfy_uv": str(new_price) if new_price else str(original.price),
            "trde_tp": encode_order_type(
                original.order_type, original.time_in_force
            ),
        }
        await self._client.request(
            endpoint=KiwoomEndpoint.ORDER,
            api_id=KiwoomApiId.ORDER_MODIFY,
            body=body,
        )
        return await self.get_order(broker_order_id)

    async def get_order(self, broker_order_id: str) -> Order:
        """단일 주문 조회. 키움은 단건 조회 API가 없을 수 있어
        미체결 조회 + 체결 조회를 합쳐 검색한다."""
        # 1) 미체결에서 검색
        open_orders = await self.get_open_orders()
        for o in open_orders:
            if o.broker_order_id == broker_order_id:
                return o
        # 2) 체결 내역에서 검색 (당일 기준)
        # TODO: kt00009 체결내역 응답 파싱 후 합치기
        raise OrderNotFoundError(broker_order_id)

    async def get_open_orders(
        self, symbol: Optional[str] = None
    ) -> list[Order]:
        """미체결 조회 (kt00007)."""
        body = {
            "all_stk_tp": "0" if symbol else "1",  # 0=종목별, 1=전체
            "trde_tp": "0",                         # 0=전체
            "stex_tp": "0",                         # 0=통합
        }
        if symbol:
            body["stk_cd"] = symbol

        data = await self._client.request(
            endpoint=KiwoomEndpoint.ACCOUNT,
            api_id=KiwoomApiId.OPEN_ORDERS,
            body=body,
        )
        return self._parse_open_orders(data)

    async def get_orders(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Order]:
        """기간 내 주문 이력 (체결+미체결)."""
        # TODO: 키움 가이드의 일자별 주문체결현황 API 호출 (kt00009 등)
        raise NotImplementedError(
            "get_orders() requires Kiwoom guide field mapping. See TODO."
        )

    async def get_trades(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Trade]:
        # TODO: 체결내역 조회 (kt00009) 응답을 Trade로 매핑
        raise NotImplementedError(
            "get_trades() requires Kiwoom guide field mapping. See TODO."
        )

    # ============================================================
    # 실시간 스트림 (WebSocket — 별도 PR)
    # ============================================================

    async def stream_quotes(
        self, symbols: list[str]
    ) -> AsyncIterator[Quote]:
        raise NotImplementedError(
            "WebSocket streaming will be implemented in a separate PR. "
            "See docs/MIGRATION.md §5."
        )
        yield  # type: ignore[unreachable]

    async def stream_trades(self) -> AsyncIterator[Trade]:
        raise NotImplementedError("WebSocket streaming TBD.")
        yield  # type: ignore[unreachable]

    async def stream_orders(self) -> AsyncIterator[Order]:
        raise NotImplementedError("WebSocket streaming TBD.")
        yield  # type: ignore[unreachable]

    # ============================================================
    # Internal — 응답 파서 (가이드 확인 후 필드명 보강 필요)
    # ============================================================

    def _parse_balance(self, data: dict[str, Any]) -> Balance:
        """kt00018 응답 → Balance.

        ※ 필드명은 키움 가이드 확정 후 최종 보강 필요.
        가이드 추정 필드:
            - prsm_dpst_aset_amt: 추정예수금
            - tot_evlt_amt: 총평가금액
            - prft_rt: 수익률
            - tot_evlt_pl: 총평가손익
        """
        cash = _to_decimal(data.get("prsm_dpst_aset_amt"))
        total_equity = _to_decimal(data.get("tot_evlt_amt"))
        total_pnl = _to_decimal(data.get("tot_evlt_pl"))
        pnl_ratio = _to_decimal(data.get("prft_rt")) / Decimal(100)

        return Balance(
            cash=cash,
            available_cash=cash,
            total_equity=total_equity,
            buying_power=cash,
            total_pnl=total_pnl,
            pnl_ratio=pnl_ratio,
            timestamp=datetime.now(timezone.utc),
            raw=data,
        )

    def _parse_positions(self, data: dict[str, Any]) -> list[Position]:
        """kt00018 응답의 stk_acnt_evlt_prst 배열 → Position 리스트."""
        items = data.get("stk_acnt_evlt_prst") or data.get("output1") or []
        positions: list[Position] = []
        for item in items:
            quantity = _to_int(item.get("rmnd_qty"))
            if quantity <= 0:
                continue
            avg_price = _to_decimal(item.get("pur_pric"))
            current_price = _to_decimal(item.get("cur_prc"))
            market_value = _to_decimal(item.get("evlt_amt"))
            cost_basis = avg_price * Decimal(quantity)
            unrealized = market_value - cost_basis

            positions.append(Position(
                symbol=str(item.get("stk_cd", "")).strip(),
                quantity=quantity,
                available_quantity=_to_int(item.get("trde_able_qty"), quantity),
                avg_price=avg_price,
                current_price=current_price,
                market_value=market_value,
                cost_basis=cost_basis,
                unrealized_pnl=unrealized,
                unrealized_pnl_ratio=(
                    unrealized / cost_basis if cost_basis > 0 else Decimal(0)
                ),
                realized_pnl=_to_decimal(item.get("rlzt_pl")),
                raw=item,
            ))
        return positions

    def _parse_quote(self, symbol: str, data: dict[str, Any]) -> Quote:
        """ka10001 응답 → Quote."""
        return Quote(
            symbol=symbol,
            last=_to_decimal(data.get("cur_prc")),
            bid=_to_decimal(data.get("bid_pric_1")),
            ask=_to_decimal(data.get("ask_pric_1")),
            bid_size=_to_int(data.get("bid_qty_1")),
            ask_size=_to_int(data.get("ask_qty_1")),
            volume=_to_int(data.get("trde_qty")),
            open=_to_decimal(data.get("open_pric")),
            high=_to_decimal(data.get("high_pric")),
            low=_to_decimal(data.get("low_pric")),
            prev_close=_to_decimal(data.get("base_pric")),
            timestamp=datetime.now(timezone.utc),
            raw=data,
        )

    def _parse_bars(
        self, symbol: str, interval: str, data: dict[str, Any]
    ) -> list[Bar]:
        """차트 응답 → Bar 리스트 (시간 오름차순)."""
        items = data.get("stk_chart") or data.get("output2") or []
        bars: list[Bar] = []
        for item in items:
            date_str = str(item.get("dt", ""))
            try:
                # 일봉: YYYYMMDD / 분봉: YYYYMMDDHHMM
                if len(date_str) == 8:
                    ts = datetime.strptime(date_str, "%Y%m%d")
                elif len(date_str) >= 12:
                    ts = datetime.strptime(date_str[:12], "%Y%m%d%H%M")
                else:
                    continue
                ts = ts.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            try:
                bars.append(Bar(
                    symbol=symbol,
                    timestamp=ts,
                    open=_to_decimal(item.get("open_pric")),
                    high=_to_decimal(item.get("high_pric")),
                    low=_to_decimal(item.get("low_pric")),
                    close=_to_decimal(item.get("cur_prc") or item.get("close_pric")),
                    volume=_to_int(item.get("trde_qty")),
                    interval=interval,
                    raw=item,
                ))
            except ValueError as e:
                # OHLC invariant 위반 — skip
                logger.debug("Skipping invalid bar %s: %s", date_str, e)
                continue
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def _parse_order_response(
        self, request: OrderRequest, data: dict[str, Any]
    ) -> Order:
        """주문 응답 → Order."""
        broker_order_id = str(data.get("ord_no") or data.get("output", {}).get("ord_no", ""))
        if not broker_order_id:
            raise BrokerError(
                "Order response missing ord_no",
                broker_message=str(data),
            )
        now = datetime.now(timezone.utc)
        return Order(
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
            status=OrderStatus.SUBMITTED,
            submitted_at=now,
            updated_at=now,
            raw=data,
        )

    def _parse_open_orders(self, data: dict[str, Any]) -> list[Order]:
        """kt00007 응답 → Order 리스트."""
        items = data.get("oso") or data.get("output1") or []
        orders: list[Order] = []
        for item in items:
            broker_order_id = str(item.get("ord_no", "")).strip()
            if not broker_order_id:
                continue

            qty = _to_int(item.get("ord_qty"))
            filled = _to_int(item.get("cntr_qty"))
            remaining = qty - filled

            try:
                order_type, tif = decode_order_type(str(item.get("trde_tp", "00")))
            except ValueError:
                order_type, tif = OrderType.LIMIT, TimeInForce.DAY

            status = decode_order_status(
                str(item.get("ord_stt", "접수")),
                remaining,
                qty,
            )
            side = OrderSide.BUY if str(item.get("io_tp_nm", "")) == "매수" else OrderSide.SELL

            orders.append(Order(
                broker_order_id=broker_order_id,
                client_order_id="",  # 키움은 client_order_id 미지원
                symbol=str(item.get("stk_cd", "")).strip(),
                side=side,
                order_type=order_type,
                time_in_force=tif,
                quantity=qty,
                price=_to_decimal(item.get("ord_uv")) or None,
                filled_quantity=filled,
                avg_fill_price=_to_decimal(item.get("cntr_pric")) or None,
                status=status,
                submitted_at=datetime.now(timezone.utc),  # TODO: 실제 시각 파싱
                updated_at=datetime.now(timezone.utc),
                raw=item,
            ))
        return orders
