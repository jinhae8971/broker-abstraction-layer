# Broker Abstraction Layer

[![CI](https://github.com/jinhae8971/broker-abstraction-layer/actions/workflows/ci.yml/badge.svg)](https://github.com/jinhae8971/broker-abstraction-layer/actions/workflows/ci.yml)

KIS, 키움, 그리고 향후 추가될 모든 증권사를 동일한 인터페이스로 다루기 위한 비동기 추상화 레이어.

## 왜 만들었나

KIS API 기반 자동매매 시스템을 키움증권으로 이관하면서, 매번 증권사를 바꿀 때마다 전략 코드까지 손대야 하는 구조를 끊어내기 위해 만들었습니다. 전략 레이어는 오직 `BrokerInterface`에만 의존하고, 증권사 어댑터는 플러그인처럼 교체됩니다.

```
Strategy Layer (Kelly Sizing, Risk Engine, Kill-Switch)
                    ↓
            BrokerInterface
                    ↑
   ┌────────────────┼────────────────┐
   │                │                │
KISBroker      KiwoomBroker     PaperBroker
                                (백테스트/테스트)
```

## 핵심 설계

| 원칙 | 구현 |
|---|---|
| **비동기 우선** | 모든 I/O는 `async`. 단일 이벤트 루프 가정 |
| **불변 도메인 모델** | `frozen=True, slots=True` dataclass, `Decimal` 금액 |
| **공통 예외 계층** | 증권사 에러는 `brokers.exceptions`로 매핑, `retriable` 플래그 노출 |
| **멱등성 보장** | `OrderRequest.client_order_id`로 24시간 중복 차단 |
| **컨텍스트 매니저** | `async with broker:` 패턴으로 토큰·WS 자동 정리 |
| **관측성** | 모든 메서드가 로깅·메트릭 진입점 |

## 빠른 시작

```bash
pip install pytest pytest-asyncio
pytest brokers/tests/ -v
```

```python
import asyncio
from decimal import Decimal
from datetime import datetime, timezone
from brokers import OrderRequest, OrderSide, OrderType, Quote
from brokers.paper import PaperBroker

async def main():
    async with PaperBroker(initial_cash=Decimal("10000000")) as broker:
        await broker.inject_quote(Quote(
            symbol="005930",
            last=Decimal("70000"),
            bid=Decimal("69900"), ask=Decimal("70100"),
            bid_size=1000, ask_size=1500, volume=0,
            open=Decimal("69500"), high=Decimal("70500"),
            low=Decimal("69000"), prev_close=Decimal("69200"),
            timestamp=datetime.now(timezone.utc),
        ))
        order = await broker.place_order(OrderRequest(
            client_order_id="momentum-005930-20260514-001",
            symbol="005930",
            side=OrderSide.BUY,
            quantity=10,
            order_type=OrderType.MARKET,
        ))
        print(f"체결가: {order.avg_fill_price}, 상태: {order.status.value}")

asyncio.run(main())
```

## 패키지 구조

```
brokers/
├── __init__.py          # public API
├── interface.py         # BrokerInterface (ABC) — 19개 추상 메서드
├── models.py            # Order, Quote, Position, Balance, Trade, Bar
├── exceptions.py        # 11종 예외 계층
├── paper.py             # PaperBroker (참조 구현 + 백테스트)
├── kis/                 # (예정) KIS 어댑터
├── kiwoom/              # (예정) 키움 REST API 어댑터
└── tests/
    └── test_broker.py   # 29개 테스트
```

## 테스트 현황

- ✅ 모델 invariant (8개)
- ✅ 인터페이스 적합성 (5개)
- ✅ 시세 조회 (3개)
- ✅ 주문 라이프사이클 (8개)
- ✅ 멱등성 (2개)
- ✅ 매도 시나리오 (2개)
- ✅ 컨텍스트 매니저 (1개)

**총 29개 테스트 통과**

## 로드맵

- [x] `BrokerInterface` ABC 확정
- [x] `PaperBroker` 참조 구현 (체결 엔진 포함)
- [ ] `KISBroker` — 기존 코드를 인터페이스에 맞춰 리팩토링
- [ ] `KiwoomBroker` — 키움 REST API 기반 신규 구현
  - [ ] 인증·토큰 매니저
  - [ ] REST 클라이언트 (Rate Limit + Retry)
  - [ ] WebSocket 실시간 스트림
  - [ ] 모의투자 환경 E2E 검증
- [ ] 병렬 운영 검증 도구 (KIS vs Kiwoom 동일 전략 정합성 비교)

자세한 마이그레이션 계획은 [docs/](./docs/) 참조.

## License

MIT (예정)
