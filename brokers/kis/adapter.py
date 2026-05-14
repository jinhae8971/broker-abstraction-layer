"""
KISBroker
=========

한국투자증권 REST API 기반 BrokerInterface 구현.

상태: **스켈레톤 (v0.1.0)**
    - 기존 KIS 자동매매 코드를 본 구조에 맞춰 마이그레이션할 때 활용.
    - 인증·REST 클라이언트 ✓
    - 응답 파서: KIS 응답 필드명 기반 (가이드 표준 필드)
    - WebSocket: 별도 PR 예정

사용자가 기존 KIS 코드를 보유하고 있다면, 본 어댑터의 메서드 안에서
기존 함수를 호출하도록 wrapping하는 방식으로 점진 이관 가능.
"""

from __future__ import annotations

import asyncio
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
from brokers.kis.auth import KISTokenManager
from brokers.kis.mappings import (
    KIS_TO_ORDER_SIDE,
    decode_order_status,
    decode_order_type,
    encode_order_type,
)
from brokers.kis.rest_client import KISRestClient
from brokers.kis.tr_codes import KISEndpoint, KISTrId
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


class KISBroker(BrokerInterface):
    """KIS REST API 어댑터.

    Args:
        app_key: KIS Developers App Key.
        app_secret: KIS Developers App Secret.
        account_no: 계좌번호 "CANO-PRDT_CD" 형식 (예: "12345678-01").
        is_mock: True면 모의투자.
        rate_limit: 초당 호출 한도. None이면 환경별 기본값 적용.
    """

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        account_no: str,
        *,
        is_mock: bool = False,
        rate_limit: Optional[int] = None,
    ) -> None:
        # CANO-PRDT_CD 분리
        if "-" not in account_no:
            raise ValueError(
                "account_no must be in 'CANO-PRDT_CD' format (e.g., '12345678-01')"
            )
        cano, prdt = account_no.split("-", 1)
        if len(cano) != 8 or len(prdt) != 2:
            raise ValueError(
                f"Invalid account format. CANO=8 digits, PRDT_CD=2 digits. "
                f"Got CANO={cano!r}, PRDT_CD={prdt!r}"
            )

        self._cano = cano
        self._prdt_cd = prdt
        self._is_mock = is_mock

        self._token_mgr = KISTokenManager(
            app_key=app_key, app_secret=app_secret, is_mock=is_mock,
        )
        self._client = KISRestClient(
            token_mgr=self._token_mgr, rate_limit=rate_limit,
        )
        self._tr = KISTrId.Mock if is_mock else KISTrId.Real
        self._connected = False
        self._idempotency: dict[str, str] = {}

    # ============================================================
    # 메타 정보
    # ============================================================

    @property
    def broker_name(self) -> str:
        return "kis"

    @property
    def is_mock(self) -> bool:
        return self._is_mock

    @property
    def account_no(self) -> str:
        return f"{self._cano[:4]}****-{self._prdt_cd}"

    # ============================================================
    # 생명주기
    # ============================================================

    async def connect(self) -> None:
        if self._connected:
            return
        await self._token_mgr.get_token()
        self._connected = True
        logger.info(
            "KISBroker connected (mock=%s, account=%s)",
            self._is_mock, self.account_no,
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
        return self._token_mgr.is_valid() and self._connected

    # ============================================================
    # 계좌
    # ============================================================

    async def get_balance(self) -> Balance:
        data = await self._client.get(
            endpoint=KISEndpoint.BALANCE,
            tr_id=self._tr.BALANCE,
            params={
                "CANO": self._cano,
                "ACNT_PRDT_CD": self._prdt_cd,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )
        return self._parse_balance(data)

    async def get_positions(self) -> list[Position]:
        data = await self._client.get(
            endpoint=KISEndpoint.BALANCE,
            tr_id=self._tr.BALANCE,
            params={
                "CANO": self._cano,
                "ACNT_PRDT_CD": self._prdt_cd,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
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
        data = await self._client.get(
            endpoint=KISEndpoint.PRICE,
            tr_id=self._tr.PRICE,
            params={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
            },
        )
        return self._parse_quote(symbol, data)

    async def get_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        results = await asyncio.gather(
            *[self.get_quote(s) for s in symbols],
            return_exceptions=True,
        )
        return {
            sym: res for sym, res in zip(symbols, results)
            if isinstance(res, Quote)
        }

    async def get_ohlcv(
        self,
        symbol: str,
        interval: str,
        count: int = 100,
        end: Optional[datetime] = None,
    ) -> list[Bar]:
        # 일/주/월봉
        if interval in ("D", "W", "M"):
            period_code = {"D": "D", "W": "W", "M": "M"}[interval]
            params = {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": "",
                "FID_INPUT_DATE_2": (
                    end.strftime("%Y%m%d") if end else
                    datetime.now().strftime("%Y%m%d")
                ),
                "FID_PERIOD_DIV_CODE": period_code,
                "FID_ORG_ADJ_PRC": "0",
            }
            data = await self._client.get(
                endpoint=KISEndpoint.DAILY_PRICE,
                tr_id=self._tr.DAILY_CHART,
                params=params,
            )
            bars = self._parse_daily_bars(symbol, interval, data)
        else:
            # 분봉
            raise NotImplementedError(
                "Minute bars require dedicated handling. "
                "See KIS guide FHKST03010200."
            )
        return bars[-count:] if len(bars) > count else bars

    # ============================================================
    # 주문
    # ============================================================

    async def place_order(self, request: OrderRequest) -> Order:
        cached_id = self._idempotency.get(request.client_order_id)
        if cached_id:
            return await self.get_order(cached_id)

        tr_id = (
            self._tr.ORDER_BUY
            if request.side == OrderSide.BUY
            else self._tr.ORDER_SELL
        )
        ord_dvsn = encode_order_type(request.order_type, request.time_in_force)

        body = {
            "CANO": self._cano,
            "ACNT_PRDT_CD": self._prdt_cd,
            "PDNO": request.symbol,
            "ORD_DVSN": ord_dvsn,
            "ORD_QTY": str(request.quantity),
            "ORD_UNPR": str(request.price) if request.price else "0",
        }

        data = await self._client.post(
            endpoint=KISEndpoint.ORDER_CASH,
            tr_id=tr_id,
            body=body,
            require_hashkey=True,
        )
        order = self._parse_order_response(request, data)
        self._idempotency[request.client_order_id] = order.broker_order_id
        return order

    async def cancel_order(self, broker_order_id: str) -> Order:
        original = await self.get_order(broker_order_id)
        if original.is_terminal:
            raise InvalidOrderError(
                f"cannot cancel terminal order: {original.status.value}"
            )

        body = {
            "CANO": self._cano,
            "ACNT_PRDT_CD": self._prdt_cd,
            "KRX_FWDG_ORD_ORGNO": "",  # 가이드: 한국거래소전송주문조직번호
            "ORGN_ODNO": broker_order_id,
            "ORD_DVSN": "00",  # 정정/취소는 00 사용
            "RVSE_CNCL_DVSN_CD": "02",  # 01=정정, 02=취소
            "ORD_QTY": str(original.remaining_quantity),
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "Y",
        }
        await self._client.post(
            endpoint=KISEndpoint.ORDER_MODIFY,
            tr_id=self._tr.ORDER_MODIFY,
            body=body,
            require_hashkey=True,
        )
        return await self.get_order(broker_order_id)

    async def modify_order(
        self,
        broker_order_id: str,
        *,
        new_price: Optional[Decimal] = None,
        new_quantity: Optional[int] = None,
    ) -> Order:
        if new_price is None and new_quantity is None:
            raise InvalidOrderError("at least one of new_price/new_quantity")
        original = await self.get_order(broker_order_id)
        if original.is_terminal:
            raise InvalidOrderError("cannot modify terminal order")
        if original.order_type == OrderType.MARKET:
            raise InvalidOrderError("cannot modify MARKET order")

        body = {
            "CANO": self._cano,
            "ACNT_PRDT_CD": self._prdt_cd,
            "KRX_FWDG_ORD_ORGNO": "",
            "ORGN_ODNO": broker_order_id,
            "ORD_DVSN": encode_order_type(
                original.order_type, original.time_in_force,
            ),
            "RVSE_CNCL_DVSN_CD": "01",  # 정정
            "ORD_QTY": str(new_quantity or original.quantity),
            "ORD_UNPR": str(new_price or original.price),
            "QTY_ALL_ORD_YN": "N",
        }
        await self._client.post(
            endpoint=KISEndpoint.ORDER_MODIFY,
            tr_id=self._tr.ORDER_MODIFY,
            body=body,
            require_hashkey=True,
        )
        return await self.get_order(broker_order_id)

    async def get_order(self, broker_order_id: str) -> Order:
        # 1) 미체결에서 검색
        open_orders = await self.get_open_orders()
        for o in open_orders:
            if o.broker_order_id == broker_order_id:
                return o
        # 2) 당일 체결 내역에서 검색
        # TODO: 당일 체결 조회 (TTTC8001R) 응답 파싱
        raise OrderNotFoundError(broker_order_id)

    async def get_open_orders(
        self, symbol: Optional[str] = None,
    ) -> list[Order]:
        data = await self._client.get(
            endpoint=KISEndpoint.OPEN_ORDERS,
            tr_id=self._tr.OPEN_ORDERS,
            params={
                "CANO": self._cano,
                "ACNT_PRDT_CD": self._prdt_cd,
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
                "INQR_DVSN_1": "0",
                "INQR_DVSN_2": "0",
            },
        )
        orders = self._parse_open_orders(data)
        if symbol:
            orders = [o for o in orders if o.symbol == symbol]
        return orders

    async def get_orders(
        self, *, start: datetime, end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Order]:
        # TODO: TTTC8001R (당일·기간) 응답 파싱 후 합치기
        raise NotImplementedError(
            "get_orders() requires KIS daily order history mapping."
        )

    async def get_trades(
        self, *, start: datetime, end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Trade]:
        # TODO: 체결 내역 응답을 Trade로 매핑
        raise NotImplementedError(
            "get_trades() requires KIS execution history mapping."
        )

    # ============================================================
    # 실시간 스트림 (WebSocket — 별도 PR)
    # ============================================================

    async def stream_quotes(
        self, symbols: list[str],
    ) -> AsyncIterator[Quote]:
        raise NotImplementedError(
            "WebSocket streaming will be implemented in a separate PR."
        )
        yield  # type: ignore[unreachable]

    async def stream_trades(self) -> AsyncIterator[Trade]:
        raise NotImplementedError("WebSocket streaming TBD.")
        yield  # type: ignore[unreachable]

    async def stream_orders(self) -> AsyncIterator[Order]:
        raise NotImplementedError("WebSocket streaming TBD.")
        yield  # type: ignore[unreachable]

    # ============================================================
    # Internal — 응답 파서
    # ============================================================

    def _parse_balance(self, data: dict[str, Any]) -> Balance:
        """잔고 조회 응답 → Balance.

        KIS 잔고 응답:
            output1: 보유종목 리스트
            output2: 계좌 요약 (배열 형태, 첫 원소 사용)
        """
        output2 = data.get("output2", [])
        if not output2:
            return Balance(
                cash=Decimal(0), available_cash=Decimal(0),
                total_equity=Decimal(0), buying_power=Decimal(0),
                total_pnl=Decimal(0), pnl_ratio=Decimal(0),
                timestamp=datetime.now(timezone.utc), raw=data,
            )
        summary = output2[0] if isinstance(output2, list) else output2

        cash = _to_decimal(summary.get("dnca_tot_amt"))           # 예수금
        total_equity = _to_decimal(summary.get("tot_evlu_amt"))   # 총평가금액
        total_pnl = _to_decimal(summary.get("evlu_pfls_smtl_amt"))
        # 수익률은 별도 필드 없으면 계산
        pnl_ratio = (
            total_pnl / (total_equity - total_pnl)
            if total_equity > total_pnl else Decimal(0)
        )
        return Balance(
            cash=cash,
            available_cash=_to_decimal(summary.get("nxdy_excc_amt"), cash),
            total_equity=total_equity,
            buying_power=_to_decimal(summary.get("prvs_rcdl_excc_amt"), cash),
            total_pnl=total_pnl,
            pnl_ratio=pnl_ratio,
            timestamp=datetime.now(timezone.utc),
            raw=data,
        )

    def _parse_positions(self, data: dict[str, Any]) -> list[Position]:
        items = data.get("output1", [])
        positions: list[Position] = []
        for item in items:
            qty = _to_int(item.get("hldg_qty"))
            if qty <= 0:
                continue
            avg_price = _to_decimal(item.get("pchs_avg_pric"))
            current_price = _to_decimal(item.get("prpr"))
            market_value = _to_decimal(item.get("evlu_amt"))
            cost_basis = avg_price * Decimal(qty)
            unrealized = market_value - cost_basis

            positions.append(Position(
                symbol=str(item.get("pdno", "")).strip(),
                quantity=qty,
                available_quantity=_to_int(item.get("ord_psbl_qty"), qty),
                avg_price=avg_price,
                current_price=current_price,
                market_value=market_value,
                cost_basis=cost_basis,
                unrealized_pnl=unrealized,
                unrealized_pnl_ratio=(
                    unrealized / cost_basis if cost_basis > 0 else Decimal(0)
                ),
                realized_pnl=Decimal(0),
                raw=item,
            ))
        return positions

    def _parse_quote(self, symbol: str, data: dict[str, Any]) -> Quote:
        output = data.get("output", {})
        return Quote(
            symbol=symbol,
            last=_to_decimal(output.get("stck_prpr")),
            bid=_to_decimal(output.get("stck_bidp")),
            ask=_to_decimal(output.get("stck_askp")),
            bid_size=_to_int(output.get("bidp_rsqn1")),
            ask_size=_to_int(output.get("askp_rsqn1")),
            volume=_to_int(output.get("acml_vol")),
            open=_to_decimal(output.get("stck_oprc")),
            high=_to_decimal(output.get("stck_hgpr")),
            low=_to_decimal(output.get("stck_lwpr")),
            prev_close=_to_decimal(output.get("stck_sdpr")),
            timestamp=datetime.now(timezone.utc),
            raw=data,
        )

    def _parse_daily_bars(
        self, symbol: str, interval: str, data: dict[str, Any],
    ) -> list[Bar]:
        items = data.get("output2", [])
        bars: list[Bar] = []
        for item in items:
            date_str = str(item.get("stck_bsop_date", ""))
            try:
                ts = datetime.strptime(date_str, "%Y%m%d").replace(
                    tzinfo=timezone.utc,
                )
            except ValueError:
                continue
            try:
                bars.append(Bar(
                    symbol=symbol,
                    timestamp=ts,
                    open=_to_decimal(item.get("stck_oprc")),
                    high=_to_decimal(item.get("stck_hgpr")),
                    low=_to_decimal(item.get("stck_lwpr")),
                    close=_to_decimal(item.get("stck_clpr")),
                    volume=_to_int(item.get("acml_vol")),
                    interval=interval,
                    raw=item,
                ))
            except ValueError as e:
                logger.debug("Skipping invalid bar %s: %s", date_str, e)
                continue
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def _parse_order_response(
        self, request: OrderRequest, data: dict[str, Any],
    ) -> Order:
        output = data.get("output", {})
        broker_order_id = str(output.get("ODNO", "")).strip()
        if not broker_order_id:
            raise BrokerError(
                "Order response missing ODNO",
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
        items = data.get("output", [])
        orders: list[Order] = []
        for item in items:
            broker_order_id = str(item.get("odno", "")).strip()
            if not broker_order_id:
                continue
            qty = _to_int(item.get("ord_qty"))
            filled = _to_int(item.get("tot_ccld_qty"))
            remaining = qty - filled
            try:
                otype, tif = decode_order_type(str(item.get("ord_dvsn", "00")))
            except ValueError:
                otype, tif = OrderType.LIMIT, TimeInForce.DAY

            side = KIS_TO_ORDER_SIDE.get(
                str(item.get("sll_buy_dvsn_cd", "")),
                OrderSide.BUY,
            )
            status = decode_order_status(
                cncl_yn=str(item.get("cncl_yn", "N")),
                remaining_qty=remaining,
                total_qty=qty,
            )
            orders.append(Order(
                broker_order_id=broker_order_id,
                client_order_id="",
                symbol=str(item.get("pdno", "")).strip(),
                side=side,
                order_type=otype,
                time_in_force=tif,
                quantity=qty,
                price=_to_decimal(item.get("ord_unpr")) or None,
                filled_quantity=filled,
                avg_fill_price=_to_decimal(item.get("avg_prvs")) or None,
                status=status,
                submitted_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
                raw=item,
            ))
        return orders
