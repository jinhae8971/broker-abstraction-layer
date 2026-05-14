# Operating Guide — kiwoom

키움 OpenAPI 기반 자동매매 시스템의 운영 환경 구축과 체크리스트.

## 1. 사전 준비

### 1-1. 키움증권 계정·계좌

- [ ] 키움증권 계좌 개설 (위탁 종합, 중개형ISA, 연금저축, 비과세 종합 중 1)
- [ ] HTS ID 발급
- [ ] OpenAPI 사용 신청 (HTS ID와 연결 필수)
- [ ] **알고리즘 계좌로 한국거래소 등록**
- [ ] 모의투자 계좌 개설 (별도 App Key 발급)

### 1-2. App Key 발급

키움 OpenAPI 포털(openapi.kiwoom.com)에서:
- App Key
- Secret Key

실전·모의 환경별로 별도 발급된다.

### 1-3. 인프라

**키움은 IP 화이트리스트 정책이므로 고정 IP 환경 필수.**

GitHub Actions 등 동적 IP 기반 서버리스 환경은 사용 불가.

권장 옵션:
- AWS Lightsail ($5/월, 고정 IP 포함)
- Oracle Cloud Free Tier (Always Free 인스턴스)
- NCP, KT Cloud (한국 리전, 한국증권사 호환성 ↑)
- 사내 서버 (방화벽 NAT 설정 필요)

설정 단계:
1. VPS 프로비저닝, 고정 IP 확보
2. 키움 OpenAPI 포털에 해당 IP를 화이트리스트에 추가
3. Python 3.11+ 설치, 패키지 의존성 설치
4. Secrets 저장 (env 변수 또는 vault)

## 2. 환경 변수

```bash
# 실전
export KIWOOM_APP_KEY="..."
export KIWOOM_APP_SECRET="..."
export KIWOOM_ACCOUNT_NO="1234567890"  # 하이픈 없는 10자리

# 모의투자 (별도 발급)
export KIWOOM_MOCK_APP_KEY="..."
export KIWOOM_MOCK_APP_SECRET="..."
export KIWOOM_MOCK_ACCOUNT_NO="..."
```

권장: Secrets Vault (AES-256-GCM) + 시작 시 복호화 후 환경변수 주입.

## 3. 검증 단계

### Phase 1 — 연결 검증
```python
async with Broker(
    app_key=os.environ["KIWOOM_MOCK_APP_KEY"],
    app_secret=os.environ["KIWOOM_MOCK_APP_SECRET"],
    account_no=os.environ["KIWOOM_MOCK_ACCOUNT_NO"],
    is_mock=True,
) as broker:
    ok = await broker.health_check()
    assert ok
```

### Phase 2 — 시세 조회 검증
주식 기본정보 응답 필드명이 본 SDK의 파서와 일치하는지 확인.
불일치 시 `kiwoom/broker.py`의 `_parse_quote`, `_parse_balance` 등을 보정.

### Phase 3 — 모의주문 E2E
1. 시장가 매수 → 잔고 확인 → 시장가 매도 → 잔고 복원
2. 지정가 주문 → 미체결 조회 → 정정 → 취소
3. 멱등성 검증: 동일 `client_order_id`로 2회 호출 → 1건만 전송

### Phase 4 — 카나리 실전 배포
1. 소액 단일 종목으로 시작 ($100 상당)
2. 1주 운영 후 거부율·체결지연·슬리피지 점검
3. 비중 단계적 확대 (10% → 30% → 50% → 100%)

## 4. 운영·관측성 체크리스트

- [ ] **토큰 만료 임박 알림** (만료 1시간 전 Telegram)
- [ ] **Rate Limit Hit Count** 일별 집계
- [ ] **주문 거부율** (rejection rate)
- [ ] **시그널-체결 지연시간** P50/P95/P99
- [ ] **킬스위치 트리거 조건** 정의 및 테스트
- [ ] **일별 손익** 자동 리포트
- [ ] **에러 로그** 중앙 집계 (Loki/CloudWatch 등)

## 5. 멱등성 운영

`client_order_id` 생성 규칙 (권장):

```python
client_order_id = f"{strategy_name}-{symbol}-{signal_ts_ms}-{uuid4_short}"
# 예: "momentum_breakout-005930-1715645822000-a1b2"
```

본 SDK의 in-memory idempotency 캐시는 프로세스 재시작 시 소실되므로,
운영 시 SQLite 또는 Redis 기반 외부 store로 교체 권장.

향후 확장 인터페이스 (예정):
```python
broker = Broker(
    ...,
    idempotency_store=RedisIdempotencyStore(redis_url="..."),
)
```

## 6. 보안

- App Key/Secret을 코드 또는 git에 절대 커밋하지 않음 (.gitignore 확인)
- Vault 또는 cloud secret manager 활용
- 계좌번호는 로그·알림에서 항상 마스킹 (`broker.account_no`가 자동 처리)
- VPS 방화벽 설정: 22(SSH IP 제한), 키움 API 아웃바운드만 허용

## 7. 결정 필요 사항

운영 시작 전 결정:

1. **VPS 사양/리전**: 한국 리전 vs 글로벌
2. **멱등성 store**: SQLite vs TimescaleDB vs Redis
3. **알람 채널**: Telegram (기존) vs Slack vs 이메일
4. **모의 검증 기간**: 카나리 진입 전 최소 몇 주
5. **자본 한도**: 자동매매 운용 자본의 상한선

## 참고

- [키움 OpenAPI 가이드](https://openapi.kiwoom.com/guide)
- [API 발급·등록 절차](https://openapi.kiwoom.com)
