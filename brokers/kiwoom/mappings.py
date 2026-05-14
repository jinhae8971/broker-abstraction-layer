"""
키움 ↔ 공통 모델 매핑
=====================

키움 API의 코드 체계와 brokers.models의 enum을 양방향 변환한다.

매핑 테이블은 한 곳에 집중하여 변경 영향을 격리한다.
"""

from __future__ import annotations

from brokers.models import OrderSide, OrderStatus, OrderType, TimeInForce


# ============================================================
# 매매구분 (side)
# ============================================================
# 키움: 1=매도, 2=매수

ORDER_SIDE_TO_KIWOOM: dict[OrderSide, str] = {
    OrderSide.BUY: "2",
    OrderSide.SELL: "1",
}

KIWOOM_TO_ORDER_SIDE: dict[str, OrderSide] = {
    v: k for k, v in ORDER_SIDE_TO_KIWOOM.items()
}


# ============================================================
# 호가구분 (매매구분/주문유형)
# ============================================================
# 키움 매매구분 코드 (국내주식):
#   00: 보통(지정가)
#   03: 시장가
#   05: 조건부지정가
#   06: 최유리지정가
#   07: 최우선지정가
#   10: 보통(IOC)
#   13: 시장가(IOC)
#   16: 최유리(IOC)
#   20: 보통(FOK)
#   23: 시장가(FOK)
#   26: 최유리(FOK)

ORDER_TYPE_TO_KIWOOM: dict[tuple[OrderType, TimeInForce], str] = {
    # DAY
    (OrderType.LIMIT, TimeInForce.DAY): "00",
    (OrderType.MARKET, TimeInForce.DAY): "03",
    (OrderType.CONDITIONAL, TimeInForce.DAY): "05",
    (OrderType.BEST, TimeInForce.DAY): "06",
    (OrderType.PRIMARY, TimeInForce.DAY): "07",
    # IOC
    (OrderType.LIMIT, TimeInForce.IOC): "10",
    (OrderType.MARKET, TimeInForce.IOC): "13",
    (OrderType.BEST, TimeInForce.IOC): "16",
    # FOK
    (OrderType.LIMIT, TimeInForce.FOK): "20",
    (OrderType.MARKET, TimeInForce.FOK): "23",
    (OrderType.BEST, TimeInForce.FOK): "26",
}

KIWOOM_TO_ORDER_TYPE: dict[str, tuple[OrderType, TimeInForce]] = {
    v: k for k, v in ORDER_TYPE_TO_KIWOOM.items()
}


def encode_order_type(
    order_type: OrderType, tif: TimeInForce
) -> str:
    """공통 (OrderType, TIF) → 키움 매매구분 코드.

    Raises:
        ValueError: 지원하지 않는 조합.
    """
    key = (order_type, tif)
    if key not in ORDER_TYPE_TO_KIWOOM:
        raise ValueError(
            f"Kiwoom does not support combination: "
            f"type={order_type.value}, tif={tif.value}"
        )
    return ORDER_TYPE_TO_KIWOOM[key]


def decode_order_type(kiwoom_code: str) -> tuple[OrderType, TimeInForce]:
    """키움 매매구분 코드 → 공통 (OrderType, TIF).

    Raises:
        ValueError: 알 수 없는 코드.
    """
    if kiwoom_code not in KIWOOM_TO_ORDER_TYPE:
        raise ValueError(f"Unknown Kiwoom order type code: {kiwoom_code!r}")
    return KIWOOM_TO_ORDER_TYPE[kiwoom_code]


# ============================================================
# 주문 상태
# ============================================================
# 키움 미체결 응답의 ord_stat / 체결 상태 (추정값. 실제 가이드 확인 필요)
#   "접수":    ACCEPTED
#   "체결":    FILLED  (잔량 0 기준)
#   "확인":    ACCEPTED
#   "취소":    CANCELLED
#   "거부":    REJECTED

ORDER_STATUS_FROM_KIWOOM: dict[str, OrderStatus] = {
    "접수": OrderStatus.ACCEPTED,
    "체결": OrderStatus.FILLED,
    "부분체결": OrderStatus.PARTIALLY_FILLED,
    "확인": OrderStatus.ACCEPTED,
    "취소": OrderStatus.CANCELLED,
    "거부": OrderStatus.REJECTED,
}


def decode_order_status(
    kiwoom_status: str, remaining_qty: int, total_qty: int
) -> OrderStatus:
    """키움 상태 문자열 + 잔량을 합쳐 정확한 OrderStatus 추론.

    키움은 "체결"이라는 표현이 부분/전량 모두에 쓰일 수 있어
    잔량 기반으로 명확히 구분한다.
    """
    if kiwoom_status in ("취소", "거부"):
        return ORDER_STATUS_FROM_KIWOOM[kiwoom_status]
    if remaining_qty == 0 and total_qty > 0:
        return OrderStatus.FILLED
    if 0 < remaining_qty < total_qty:
        return OrderStatus.PARTIALLY_FILLED
    return OrderStatus.ACCEPTED
