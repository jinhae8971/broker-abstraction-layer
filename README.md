# kiwoom

[![CI](https://github.com/jinhae8971/broker-abstraction-layer/actions/workflows/ci.yml/badge.svg)](https://github.com/jinhae8971/broker-abstraction-layer/actions/workflows/ci.yml)

키움증권 OpenAPI 기반 비동기 자동매매 SDK.

## 설계 원칙

| 원칙 | 구현 |
|---|---|
| **단일 진입점** | `Broker` 클래스 하나. ABC 없이 키움 직결 |
| **비동기 우선** | 모든 I/O는 `async`. 단일 이벤트 루프 |
| **불변 도메인 모델** | `frozen=True, slots=True` dataclass, `Decimal` 금액, tz-aware datetime |
| **명확한 예외 계층** | 키움 `return_code` → `kiwoom.exceptions`, `retriable` 플래그 노출 |
| **멱등성 보장** | `OrderRequest.client_order_id`로 동일 시그널 중복 차단 |
| **자동 갱신** | 토큰 만료 5분 전 사전 갱신, `asyncio.Lock`으로 동시성 보호 |
| **Rate Limiting** | Token Bucket으로 초당 5건 강제 |
| **관측성** | 모든 메서드가 로깅 진입점 |

## 빠른 시작

```bash
pip install httpx pytest pytest-asyncio
pytest kiwoom/tests/ -v
```

```python
import asyncio, os
from decimal import Decimal
from kiwoom import Broker, OrderRequest, OrderSide, OrderType

async def main():
    async with Broker(
        app_key=os.environ["KIWOOM_APP_KEY"],
        app_secret=os.environ["KIWOOM_APP_SECRET"],
        account_no=os.environ["KIWOOM_ACCOUNT_NO"],  # 10자리
        is_mock=True,  # 모의투자
    ) as broker:
        # 잔고 조회
        balance = await broker.get_balance()
        print(f"예수금: {balance.cash:,}원")

        # 시세
        quote = await broker.get_quote("005930")
        print(f"삼성전자: {quote.last:,}원 (spread={quote.spread})")

        # 주문 (멱등성 보장)
        order = await broker.place_order(OrderRequest(
            client_order_id="momentum-005930-20260514-001",
            symbol="005930",
            side=OrderSide.BUY,
            quantity=10,
            order_type=OrderType.LIMIT,
            price=Decimal("70000"),
        ))
        print(f"주문번호: {order.broker_order_id}, 상태: {order.status.value}")

asyncio.run(main())
```

## 핵심 전제

키움 REST API 사용 전 확인해야 할 제약사항:

| 제약 | 영향 |
|---|---|
| **IP 화이트리스트** | 허용 IP에서만 호출 가능 → GitHub Actions 등 동적 IP 환경 사용 불가, 고정 IP VPS 필요 |
| **거래 가능 자산** | 국내주식(ETF/ETN)만. 해외주식·파생은 불가 |
| **알고리즘 계좌 등록** | 한국거래소에 알고리즘 계좌로 사전 등록 |
| **계좌 요건** | 위탁 종합, 중개형ISA, 연금저축, 비과세 종합 |

## 패키지 구조

```
kiwoom/
├── __init__.py          # public API
├── broker.py            # Broker 클래스 (단일 진입점)
├── auth.py              # TokenManager (자동 갱신, lock)
├── rest.py              # RestClient + TokenBucket + 에러 매핑
├── codes.py             # API ID, 엔드포인트, 매매구분 매핑
├── models.py            # Order/Quote/Position/Balance/Bar/Trade
├── exceptions.py        # 키움 예외 계층
└── tests/
    ├── test_models.py   # 도메인 모델 invariant
    └── test_broker.py   # 매핑/인증/REST/Broker 응답 파서
```

## API 개요

### 메타·생명주기

```python
async with Broker(...) as broker:
    ok = await broker.health_check()
```

### 계좌

```python
balance = await broker.get_balance()
positions = await broker.get_positions()
samsung = await broker.get_position("005930")
```

### 시세

```python
quote = await broker.get_quote("005930")
quotes = await broker.get_quotes(["005930", "000660", "035420"])
daily = await broker.get_ohlcv("005930", interval="D", count=120)
minute = await broker.get_ohlcv("005930", interval="1m", count=60)
```

### 주문

```python
order = await broker.place_order(OrderRequest(
    client_order_id="strategy-symbol-timestamp",
    symbol="005930",
    side=OrderSide.BUY,
    quantity=10,
    order_type=OrderType.LIMIT,
    price=Decimal("70000"),
    time_in_force=TimeInForce.DAY,
))

# 조회
open_orders = await broker.get_open_orders()
order = await broker.get_order(broker_order_id="ORD-1001")

# 정정·취소
await broker.modify_order(order.broker_order_id, new_price=Decimal("69500"))
await broker.cancel_order(order.broker_order_id)
```

## 호가구분 (OrderType × TimeInForce)

키움 매매구분 코드(`trde_tp`)는 11개 조합을 지원:

| OrderType | DAY | IOC | FOK |
|---|---|---|---|
| LIMIT (지정가) | 00 | 10 | 20 |
| MARKET (시장가) | 03 | 13 | 23 |
| BEST (최유리지정가) | 06 | 16 | 26 |
| CONDITIONAL (조건부지정가) | 05 | — | — |
| PRIMARY (최우선지정가) | 07 | — | — |

`kiwoom.encode_order_type(order_type, tif)`로 자동 변환.

## 예외 처리

모든 키움 에러는 `kiwoom.exceptions.KiwoomError`를 상속.

```python
from kiwoom import (
    AuthenticationError, PermissionDeniedError,
    InvalidOrderError, InsufficientFundsError,
    OrderRejectedError, MarketClosedError,
    RateLimitError, TransportError,
)

try:
    await broker.place_order(req)
except InsufficientFundsError as e:
    logger.error(f"자금 부족: {e.broker_message}")
except RateLimitError as e:
    await asyncio.sleep(e.retry_after or 1.0)
    # 재시도
except KiwoomError as e:
    logger.exception(f"[{e.broker_code}] {e}")
```

`retriable` 플래그로 재시도 가능 여부 판단:

```python
except KiwoomError as e:
    if e.retriable:
        await asyncio.sleep(1.0)
        # 재시도
    else:
        raise
```

## 테스트 현황

- 도메인 모델 invariant ✓
- 매핑 round-trip ✓
- TokenBucket 한도 강제 ✓
- TokenManager 자동 갱신·동시성 ✓
- REST 에러 매플링 ✓
- Broker 응답 파서 ✓

Python 3.11/3.12 매트릭스 CI에서 자동 검증.

## 로드맵

- [x] 인증·토큰 매니저
- [x] REST 클라이언트 + Rate Limiter
- [x] 잔고·시세·주문 본체
- [x] 멱등성 가드 (in-memory)
- [ ] WebSocket 실시간 스트림 (재연결·재구독·Heartbeat)
- [ ] 체결 내역 조회 (kt00009) — `get_orders`, `get_trades`
- [ ] 모의투자 환경 E2E 통합 테스트
- [ ] 외부 멱등성 store (SQLite/Redis) 어댑터
- [ ] 관측성: Prometheus 메트릭 노출

## 참고 자료

- [키움 OpenAPI 가이드](https://openapi.kiwoom.com/guide)
- 운영 시 [고정 IP VPS 인프라](./docs/INFRASTRUCTURE.md) 참조 (예정)

## License

MIT (예정)
