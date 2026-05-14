# Broker Abstraction Layer

KIS, 키움, 그리고 향후 추가될 모든 증권사를 동일한 인터페이스로 다루기 위한 추상화 레이어.

## 구조

```
brokers/
├── __init__.py          # public API
├── interface.py         # BrokerInterface (ABC)
├── models.py            # Order, Quote, Position, Balance 등 도메인 모델
├── exceptions.py        # 예외 계층
├── paper.py             # PaperBroker (참조 구현 + 백테스트)
├── kis/                 # (예정) KIS 구현체
└── kiwoom/              # (예정) 키움 구현체
```

## 핵심 설계

### 1. 단방향 의존성
```
Strategy Layer
     ↓
BrokerInterface  ←  전략은 오직 이 인터페이스에만 의존
     ↑
[KISBroker | KiwoomBroker | PaperBroker]
```

### 2. 불변 도메인 모델
모든 모델은 `frozen=True` dataclass. 상태 변경은 새 인스턴스 생성으로만 가능.
`Decimal` 사용으로 부동소수점 오차 제거.

### 3. 멱등성 보장
`OrderRequest.client_order_id`를 통한 24시간 중복 차단.
권장 포맷: `f"{strategy}-{symbol}-{signal_ts_ms}-{uuid_short}"`

### 4. 비동기 우선
모든 I/O는 `async`. 동기 호출자는 `asyncio.run()`으로 래핑.

## 빠른 시작

### 백테스트·페이퍼 트레이딩

```python
import asyncio
from decimal import Decimal
from datetime import datetime, timezone
from brokers import OrderRequest, OrderSide, OrderType, Quote
from brokers.paper import PaperBroker

async def main():
    async with PaperBroker(initial_cash=Decimal("10000000")) as broker:
        # 시세 주입 (백테스트에서는 historical bar replay)
        await broker.inject_quote(Quote(
            symbol="005930",
            last=Decimal("70000"),
            bid=Decimal("69900"), ask=Decimal("70100"),
            bid_size=1000, ask_size=1500, volume=0,
            open=Decimal("69500"), high=Decimal("70500"),
            low=Decimal("69000"), prev_close=Decimal("69200"),
            timestamp=datetime.now(timezone.utc),
        ))
        
        # 시장가 매수
        order = await broker.place_order(OrderRequest(
            client_order_id="momentum-005930-20260514-001",
            symbol="005930",
            side=OrderSide.BUY,
            quantity=10,
            order_type=OrderType.MARKET,
        ))
        print(f"체결가: {order.avg_fill_price}, 상태: {order.status}")
        
        # 잔고 확인
        balance = await broker.get_balance()
        print(f"평가금액: {balance.total_equity}, 손익: {balance.total_pnl}")

asyncio.run(main())
```

### 전략 코드는 broker-agnostic하게

```python
class MomentumStrategy:
    def __init__(self, broker: BrokerInterface):
        self.broker = broker  # 인터페이스에만 의존
    
    async def execute_signal(self, symbol: str, signal_ts_ms: int):
        quote = await self.broker.get_quote(symbol)
        balance = await self.broker.get_balance()
        
        # Kelly sizing
        quantity = self._calculate_kelly_size(balance, quote)
        
        # 멱등성 키 생성
        client_id = f"momentum-{symbol}-{signal_ts_ms}"
        
        try:
            order = await self.broker.place_order(OrderRequest(
                client_order_id=client_id,
                symbol=symbol,
                side=OrderSide.BUY,
                quantity=quantity,
                order_type=OrderType.LIMIT,
                price=quote.ask,
            ))
            return order
        except InsufficientFundsError:
            return None
```

`broker`를 `KiwoomBroker(...)` 또는 `KISBroker(...)`로 교체하기만 하면 됨.

## 구현체 추가 가이드

새 증권사 추가 시 다음 메서드를 구현하면 됩니다.

| 카테고리 | 메서드 | 우선순위 |
|---|---|---|
| 메타 | `broker_name`, `is_mock`, `account_no` | 필수 |
| 생명주기 | `connect`, `disconnect`, `health_check` | 필수 |
| 계좌 | `get_balance`, `get_positions`, `get_position` | 필수 |
| 시세 | `get_quote`, `get_quotes`, `get_ohlcv` | 필수 |
| 주문 | `place_order`, `cancel_order`, `get_order`, `get_open_orders` | 필수 |
| 주문 (선택) | `modify_order`, `get_orders`, `get_trades` | 권장 |
| 스트림 | `stream_quotes`, `stream_trades`, `stream_orders` | 권장 |

구현체는 반드시:
1. 증권사 응답을 `brokers.models`로 변환
2. 증권사 에러를 `brokers.exceptions`로 매핑
3. `tests/test_broker.py`의 `TestBrokerCompliance` 시나리오 통과

## 테스트

```bash
pytest brokers/tests/ -v
```

현재 29개 테스트 통과 (인터페이스 적합성, 주문 라이프사이클, 멱등성, 매도 시나리오, 컨텍스트 매니저).
