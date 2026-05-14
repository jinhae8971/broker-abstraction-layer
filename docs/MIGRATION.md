# KIS → 키움증권 마이그레이션 설계서

> KIS API 기반 자동매매 시스템을 키움증권 REST API로 이관하는 상세 설계 문서.

## 목차

1. [핵심 전제 (Critical Constraints)](#1-핵심-전제)
2. [시스템 아키텍처 (To-Be)](#2-시스템-아키텍처-to-be)
3. [Broker 추상 인터페이스](#3-broker-추상-인터페이스)
4. [KiwoomBroker 구현 설계](#4-kiwoombroker-구현-설계)
5. [실시간 시세 (WebSocket) 설계](#5-실시간-시세-websocket-설계)
6. [멱등성·주문 안전성 설계](#6-멱등성주문-안전성-설계)
7. [마이그레이션 단계별 계획](#7-마이그레이션-단계별-계획)
8. [운영·관측성 체크리스트](#8-운영관측성-체크리스트)
9. [결정 필요 사항](#9-결정-필요-사항)

---

## 1. 핵심 전제

키움 REST API의 결정적 제약사항부터 확인해야 한다.

| 제약 | 내용 | 시스템 영향 |
|---|---|---|
| **IP 화이트리스트** | 허용된 IP에서만 API 요청 허용 | GitHub Actions 같은 동적 IP 환경 사용 불가 → **고정 IP 인프라 필수** |
| **거래 가능 자산** | 국내주식(ETF/ETN 포함)만 거래 가능 | 해외주식·선물옵션 전략 있다면 분리 필요 |
| **계좌 요건** | 위탁 종합, 중개형ISA, 연금저축, 비과세 종합 가능 | KIS와 동등 |
| **알고리즘 계좌 등록** | OpenAPI 사용 시 한국거래소에 알고리즘 계좌로 등록 | 거래소 등록 절차 필요 |

> **즉시 결정 필요**: 기존 KIS가 GitHub Actions 위에서 돌고 있다면 키움 전환 시 **고정 IP가 있는 VPS 또는 사내 서버**로 인프라 변경이 동반된다. AWS Lightsail, Oracle Cloud Free Tier, NCP 등 검토 필요.

## 2. 시스템 아키텍처 (To-Be)

```
┌─────────────────────────────────────────────────────────────┐
│                  Strategy & Decision Layer                  │
│  (Kelly Sizing, Risk Engine, Signal Generator, Kill-Switch) │
│                    ※ 기존 코드 100% 재사용                  │
└──────────────────────────┬──────────────────────────────────┘
                           │
              ┌────────────▼────────────┐
              │  BrokerInterface (ABC)  │  ← 신규 추상 레이어
              └────────────┬────────────┘
                           │
       ┌───────────────────┼───────────────────┐
       │                   │                   │
┌──────▼──────┐    ┌──────▼──────┐    ┌──────▼──────┐
│ KISBroker   │    │ KiwoomBroker│    │ PaperBroker │
│ (legacy)    │    │ (신규)      │    │ (백테스트)  │
└─────────────┘    └─────────────┘    └─────────────┘
       │                   │
       │           ┌───────┴───────┐
       │           │               │
       │     ┌─────▼─────┐  ┌─────▼─────┐
       │     │ REST API  │  │ WebSocket │
       │     │ Client    │  │ Streamer  │
       │     └───────────┘  └───────────┘
       │
┌──────▼─────────────────────────────────────────────────────┐
│         Infrastructure Layer (고정 IP VPS 필수)            │
│  ├ Secrets Vault (AES-256-GCM, 기존 재사용)                │
│  ├ Token Manager (자동 갱신)                                │
│  ├ Rate Limiter (Token Bucket)                              │
│  └ Circuit Breaker / Retry / Idempotency                    │
└─────────────────────────────────────────────────────────────┘
```

## 3. Broker 추상 인터페이스

기존 KIS 종속 코드를 분리하면서 동시에 향후 확장성도 확보하는 핵심 레이어.

`brokers/interface.py`에 ABC로 정의되어 있으며, 19개의 추상 메서드로 구성된다.

| 카테고리 | 메서드 |
|---|---|
| 메타 | `broker_name`, `is_mock`, `account_no` |
| 생명주기 | `connect`, `disconnect`, `health_check` |
| 계좌 | `get_balance`, `get_positions`, `get_position` |
| 시세 | `get_quote`, `get_quotes`, `get_ohlcv` |
| 주문 | `place_order`, `cancel_order`, `modify_order`, `get_order`, `get_open_orders`, `get_orders`, `get_trades` |
| 스트림 | `stream_quotes`, `stream_trades`, `stream_orders` |

상세 사양은 `brokers/interface.py` docstring 참조.

## 4. KiwoomBroker 구현 설계

### 4.1 디렉토리 구조

```
brokers/kiwoom/
├── __init__.py
├── adapter.py             # KiwoomBroker (BrokerInterface 구현)
├── rest_client.py         # httpx 기반 REST 클라이언트
├── ws_client.py           # websockets 기반 실시간 스트림
├── auth.py                # 토큰 발급/갱신
├── mappings.py            # enum 변환 (OrderType↔호가구분코드)
├── tr_codes.py            # API ID 상수
└── models.py              # pydantic 응답 모델
```

### 4.2 인증·토큰 관리

키움 REST는 KIS와 동일한 OAuth2 client_credentials 방식이지만 엔드포인트와 갱신 정책이 다르다.

- **엔드포인트**: `https://api.kiwoom.com/oauth2/token` (실전) / `https://mockapi.kiwoom.com/oauth2/token` (모의)
- **요청 본문**: `{grant_type, appkey, secretkey}`
- **응답**: `{token, expires_dt}` (YYYYMMDDHHMMSS 포맷)
- **만료 5분 전 자동 갱신** + `asyncio.Lock`으로 동시 갱신 방지

### 4.3 핵심 매핑 테이블

| BrokerInterface 메서드 | KIS TR_ID | 키움 API ID | 엔드포인트 | 비고 |
|---|---|---|---|---|
| `get_balance()` | `TTTC8434R` | `kt00018` | `/api/dostk/acnt` | 계좌평가잔고 |
| `get_positions()` | `TTTC8434R` 동일 | `kt00018` | 동일 | 잔고에서 분리 |
| `get_quote()` | `FHKST01010100` | `ka10001` | `/api/dostk/stkinfo` | 주식기본정보 |
| `get_ohlcv("D")` | `FHKST03010100` | `ka10081` | `/api/dostk/chart` | 일봉 |
| `get_ohlcv("1m")` | 동일 | `ka10080` | 동일 | 분봉 |
| `place_order(BUY)` | `TTTC0802U` | `kt10000` | `/api/dostk/ordr` | 주식 매수 |
| `place_order(SELL)` | `TTTC0801U` | `kt10001` | 동일 | 주식 매도 |
| `cancel_order()` | `TTTC0803U` | `kt10003` | 동일 | 주식 취소 |
| `modify_order()` | 별도 TR | `kt10002` | 동일 | 주식 정정 |
| `get_open_orders()` | `TTTC8036R` | `kt00007` | `/api/dostk/acnt` | 미체결 |

> ※ 위 API ID는 키움 REST API 가이드(openapi.kiwoom.com/guide)에서 최종 확인 후 확정. 일부는 변경 가능성 있음.

### 4.4 호가구분 코드 매핑

가장 실수가 잦은 영역. enum 변환 레이어를 반드시 두어야 한다.

```python
# 키움 매매구분 코드
KIWOOM_ORDER_TYPE_MAP = {
    OrderType.LIMIT:       "00",  # 보통(지정가)
    OrderType.MARKET:      "03",  # 시장가
    OrderType.CONDITIONAL: "05",  # 조건부지정가
    OrderType.BEST:        "06",  # 최유리지정가
    # 07: 최우선지정가
    # 10/13/16: IOC 변형
    # 20/23: FOK 변형
}

KIWOOM_SIDE_MAP = {
    OrderSide.BUY:  "2",  # 매수
    OrderSide.SELL: "1",  # 매도
}
```

### 4.5 Rate Limiting

키움은 보수적으로 운영 권장. **Token Bucket 알고리즘**으로 초당 5건 제한 구현.

- 호출 직전 `bucket.acquire()` 대기
- 잔여 토큰 미달 시 `sleep((1 - tokens) / rate)` 후 진행
- 99/100 초당 한도 도달 시 알림

## 5. 실시간 시세 (WebSocket) 설계

### 5.1 구조적 차이

| 항목 | KIS | 키움 |
|---|---|---|
| URL | `ws://ops.koreainvestment.com:21000` | `wss://api.kiwoom.com:10000/api/dostk/websocket` |
| 인증 | approval_key 별도 발급 | REST 토큰 재사용 |
| 메시지 포맷 | `tr_id\|tr_key\|...` 파이프 구분 | JSON |
| 종목 식별 | HDFSCNT0 등 TR 코드 | 0A/0B 등 type 코드 |
| 동시 구독 한도 | 40종목 | 별도 확인 필요 |

### 5.2 재연결·복원 전략

```python
async def run(self):
    backoff = 1
    while not self._stopped:
        try:
            async with websockets.connect(self.url) as ws:
                await self._authenticate(ws)
                await self._resubscribe(ws)  # 끊김 후 재구독
                backoff = 1
                await self._handle_messages(ws)
        except (websockets.ConnectionClosed, OSError) as e:
            self.logger.warning(f"WS disconnected: {e}, retry in {backoff}s")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)  # 지수 백오프
```

### 5.3 필수 요건

- **자동 재연결** + 지수 백오프
- **구독 상태 in-memory 보관** → 재연결 시 자동 재구독
- **Heartbeat 송신** (PING/PONG)
- **메시지 큐 버퍼링** → 다운스트림 처리 지연 시 드롭 정책 명시

## 6. 멱등성·주문 안전성 설계

자동매매에서 가장 위험한 시나리오는 **중복 주문**.
키움 REST는 KIS와 달리 client_order_id를 명시적으로 지원하지 않을 수 있어 애플리케이션 레벨에서 보강한다.

### 6.1 IdempotencyGuard

```python
class IdempotencyGuard:
    """동일 client_order_id에 대해 24시간 내 중복 주문 차단"""
    def __init__(self, store):  # SQLite 또는 Redis
        self.store = store

    async def submit(self, client_order_id: str, order_fn) -> Order:
        cached = await self.store.get(f"order:{client_order_id}")
        if cached:
            return Order.parse_raw(cached)  # 기존 주문 반환

        order = await order_fn()
        await self.store.set(
            f"order:{client_order_id}",
            order.json(),
            ttl=86400,
        )
        return order
```

### 6.2 client_order_id 생성 규칙

`f"{strategy_name}-{symbol}-{signal_timestamp_ms}"` 또는
`f"{strategy_name}-{symbol}-{signal_ts_ms}-{uuid4_short}"`

동일 시그널의 재실행을 안전하게 방지.

## 7. 마이그레이션 단계별 계획

### Phase 0 — 사전 준비 (1주)
- [ ] 키움 REST API 사용 등록 (HTS ID 연결 필수)
- [ ] 모의투자 계좌 신청 및 별도 App Key 발급
- [ ] 고정 IP 인프라 확보 (VPS 또는 사내 서버)
- [ ] 알고리즘 계좌 등록 절차 진행

### Phase 1 — 추상화 레이어 구축 (1주)
- [x] `BrokerInterface` ABC 정의
- [x] `PaperBroker` 참조 구현
- [ ] 기존 KIS 코드를 `KISBroker`로 리팩토링
- [ ] 전략 레이어의 직접 KIS 호출을 모두 `self.broker.xxx()`로 치환
- [ ] 회귀 테스트: 기존 KIS 환경에서 동작 동일성 확인

### Phase 2 — KiwoomBroker 골격 (1주)
- [ ] 인증·토큰 매니저 구현
- [ ] REST 클라이언트 + Rate Limiter
- [ ] 단위 테스트 (모의투자 환경, 시세 조회만)

### Phase 3 — 주문·잔고 (1.5주)
- [ ] 잔고/포지션 조회 → 주문 → 정정/취소 → 미체결 조회 순서로 구현
- [ ] 모의투자 환경 E2E 테스트
- [ ] 멱등성 가드 통합

### Phase 4 — 실시간 시세 (1주)
- [ ] WebSocket 클라이언트
- [ ] 재연결·재구독·Heartbeat
- [ ] 체결 실시간 스트림

### Phase 5 — 병렬 운영 검증 (2주)
- [ ] KIS 실전 + 키움 모의를 **동일 전략으로 병렬 실행**
- [ ] 시그널·체결가·슬리피지·지연시간 비교 대시보드
- [ ] 정합성 99% 이상 확보

### Phase 6 — 카나리 → 전환 (1주)
- [ ] 키움 실전 계좌에 **소액 단일 종목**으로 카나리 배포
- [ ] 단계적 비중 확대 (10% → 30% → 50% → 100%)
- [ ] KIS 워크플로우 점진적 비활성화

**총 예상 기간: 8주 (1인 기준)**

## 8. 운영·관측성 체크리스트

기존 GitHub Actions 기반 모니터링은 유지하되 다음 항목을 추가한다.

- [ ] **토큰 만료 임박 알림** (만료 1시간 전 Telegram)
- [ ] **Rate Limit Hit Count** 일별 추이
- [ ] **WS 재연결 횟수** 일별 추이
- [ ] **주문 거부율** (rejection rate) 모니터링
- [ ] **시그널-체결 간 지연시간** P50/P95/P99
- [ ] **킬스위치 트리거 조건** 키움 코드 체계로 재매핑

## 9. 결정 필요 사항

이번 주 안에 결정해야 할 항목들.

1. **인프라 선택**: VPS 사양과 리전 (IP 고정 필수)
2. **DB 선택**: 멱등성 스토어를 SQLite로 갈지, 기존 TimescaleDB에 통합할지
3. **모의투자 우선 기간**: 카나리 진입 전 모의에서 최소 몇 주 검증할지
4. **KIS 병렬 운영 기간**: 양쪽 동시 운영 동안 자본 배분 비율
5. **알고리즘 계좌 등록**: 거래소 신고 일정

---

## 참고 자료

- [키움 REST API 가이드](https://openapi.kiwoom.com/guide)
- [한국투자증권 OpenAPI](https://apiportal.koreainvestment.com/intro)
- [KiwoomRestApi.Net (.NET wrapper 참고용)](https://github.com/dongbin300/KiwoomRestApi.Net)
