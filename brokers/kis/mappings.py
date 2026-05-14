"""
KIS ↔ 공통 모델 매핑
====================

KIS API 코드 체계와 brokers.models의 enum을 양방향 변환.
"""

from __future__ import annotations

from brokers.models import OrderSide, OrderStatus, OrderType, TimeInForce


# ============================================================
# 매매구분 (KIS: 매수/매도는 TR ID로 구분, side 자체 코드 없음)
# ============================================================

# 미체결 응답의 sll_buy_dvsn_cd:
#   01: 매도, 02: 매수
KIS_TO_ORDER_SIDE: dict[str, OrderSide] = {
    "01": OrderSide.SELL,
    "02": OrderSide.BUY,
}


# ============================================================
# 호가구분 (ORD_DVSN)
# ============================================================

ORDER_TYPE_TO_KIS: dict[tuple[OrderType, TimeInForce], str] = {
    # DAY
    (OrderType.LIMIT, TimeInForce.DAY): "00",
    (OrderType.MARKET, TimeInForce.DAY): "01",
    (OrderType.CONDITIONAL, TimeInForce.DAY): "02",
    (OrderType.BEST, TimeInForce.DAY): "03",
    (OrderType.PRIMARY, TimeInForce.DAY): "04",
    # IOC
    (OrderType.LIMIT, TimeInForce.IOC): "11",
    (OrderType.MARKET, TimeInForce.IOC): "13",
    (OrderType.BEST, TimeInForce.IOC): "15",
    # FOK
    (OrderType.LIMIT, TimeInForce.FOK): "12",
    (OrderType.MARKET, TimeInForce.FOK): "14",
    (OrderType.BEST, TimeInForce.FOK): "16",
}

KIS_TO_ORDER_TYPE: dict[str, tuple[OrderType, TimeInForce]] = {
    v: k for k, v in ORDER_TYPE_TO_KIS.items()
}


def encode_order_type(
    order_type: OrderType, tif: TimeInForce
) -> str:
    """공통 (OrderType, TIF) → KIS ORD_DVSN."""
    key = (order_type, tif)
    if key not in ORDER_TYPE_TO_KIS:
        raise ValueError(
            f"KIS does not support combination: "
            f"type={order_type.value}, tif={tif.value}"
        )
    return ORDER_TYPE_TO_KIS[key]


def decode_order_type(kis_code: str) -> tuple[OrderType, TimeInForce]:
    """KIS ORD_DVSN → 공통 (OrderType, TIF)."""
    if kis_code not in KIS_TO_ORDER_TYPE:
        raise ValueError(f"Unknown KIS order type code: {kis_code!r}")
    return KIS_TO_ORDER_TYPE[kis_code]


# ============================================================
# 주문 상태 (KIS 미체결 조회 응답 기준)
# ============================================================

def decode_order_status(
    cncl_yn: str,
    remaining_qty: int,
    total_qty: int,
    rjct_qty: int = 0,
) -> OrderStatus:
    """KIS 응답 필드 → OrderStatus.

    Args:
        cncl_yn: 취소여부 ('Y'면 취소).
        remaining_qty: 잔량.
        total_qty: 주문수량.
        rjct_qty: 거부수량.
    """
    if cncl_yn == "Y":
        return OrderStatus.CANCELLED
    if rjct_qty == total_qty and total_qty > 0:
        return OrderStatus.REJECTED
    if remaining_qty == 0 and total_qty > 0:
        return OrderStatus.FILLED
    if 0 < remaining_qty < total_qty:
        return OrderStatus.PARTIALLY_FILLED
    return OrderStatus.ACCEPTED
