"""
BrokerInterface
===============

모든 증권사 어댑터(KIS, Kiwoom, Paper)가 구현해야 할 추상 인터페이스.

설계 원칙
---------
1. **비동기 우선**: 모든 I/O는 async. 동기 호출자는 asyncio.run()으로 래핑.
2. **공통 모델만 사용**: 구현체는 증권사 응답을 반드시 brokers.models로 변환하여 반환.
3. **공통 예외만 raise**: 증권사 에러 코드는 brokers.exceptions로 매핑.
4. **컨텍스트 매니저 지원**: `async with broker: ...` 패턴으로 리소스 정리 보장.
5. **멱등성**: place_order는 client_order_id 기반으로 중복 제출에 안전해야 함.
6. **관측성**: 모든 메서드는 호출 단위로 로깅·메트릭이 가능한 진입점이어야 함.

전략 레이어의 의존성은 오직 본 인터페이스에만 향한다.
구현체 교체는 DI 설정 변경만으로 가능해야 한다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import AsyncIterator, Optional, Type

from brokers.models import (
    Balance,
    Bar,
    Order,
    OrderRequest,
    Position,
    Quote,
    Trade,
)


class BrokerInterface(ABC):
    """증권사 어댑터 공통 인터페이스.

    구현체 명명 규약:
        - 클래스명: {증권사}Broker  (예: KISBroker, KiwoomBroker, PaperBroker)
        - 모듈 경로: brokers.{증권사_소문자}.adapter

    Lifecycle:
        broker = KiwoomBroker(app_key=..., app_secret=...)
        async with broker:
            balance = await broker.get_balance()
            order = await broker.place_order(req)
        # __aexit__에서 토큰 폐기, WS 종료, 커넥션 풀 정리 수행

    Threading:
        - 단일 이벤트 루프에서만 사용한다.
        - 멀티프로세스 환경은 각 프로세스가 별도 인스턴스를 보유한다.
    """

    # ============================================================
    # 메타 정보
    # ============================================================

    @property
    @abstractmethod
    def broker_name(self) -> str:
        """구현체 식별자 (예: 'kis', 'kiwoom', 'paper').

        로깅, 메트릭 태그, 멱등성 키 네임스페이스에 사용된다.
        """
        ...

    @property
    @abstractmethod
    def is_mock(self) -> bool:
        """모의투자 환경 여부.

        True인 경우 전략 레이어는 실거래 가드(킬스위치 임계값 등)를
        완화 적용할 수 있다.
        """
        ...

    @property
    @abstractmethod
    def account_no(self) -> str:
        """계좌번호 (마스킹된 표시용 형태 권장)."""
        ...

    # ============================================================
    # 생명주기
    # ============================================================

    @abstractmethod
    async def connect(self) -> None:
        """인증, 토큰 발급, 커넥션 풀 초기화.

        - 토큰 발급 실패 시 AuthenticationError raise
        - 본 메서드 호출 후에만 다른 메서드 사용 가능

        Idempotent: 이미 연결된 상태에서 재호출 시 no-op.
        """
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """토큰 폐기, WS 종료, 커넥션 정리.

        Idempotent: 미연결 상태에서 호출되어도 예외 없이 종료한다.
        """
        ...

    async def __aenter__(self) -> "BrokerInterface":
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[TracebackType],
    ) -> None:
        await self.disconnect()

    @abstractmethod
    async def health_check(self) -> bool:
        """서비스 가용성 확인 (cheap call).

        - REST: 토큰 유효성 검증용 가벼운 GET
        - WS: 마지막 heartbeat 시각 검증
        - 실패 시 False 반환, 예외 raise 금지
        """
        ...

    # ============================================================
    # 계좌
    # ============================================================

    @abstractmethod
    async def get_balance(self) -> Balance:
        """계좌 잔고 조회.

        Raises:
            AuthenticationError, TransportError, RateLimitError
        """
        ...

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        """보유 포지션 전체 조회.

        보유 종목이 없으면 빈 리스트.
        """
        ...

    @abstractmethod
    async def get_position(self, symbol: str) -> Optional[Position]:
        """특정 종목 포지션 조회.

        Returns:
            보유 없음이면 None.
        """
        ...

    # ============================================================
    # 시세
    # ============================================================

    @abstractmethod
    async def get_quote(self, symbol: str) -> Quote:
        """단일 종목 현재가 스냅샷.

        Raises:
            SymbolNotFoundError
        """
        ...

    @abstractmethod
    async def get_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        """다중 종목 현재가 일괄 조회.

        구현체가 배치 API를 지원하지 않으면 내부에서 동시 호출.
        존재하지 않는 종목은 결과 dict에서 제외(예외 raise 금지).
        """
        ...

    @abstractmethod
    async def get_ohlcv(
        self,
        symbol: str,
        interval: str,                   # "1m", "5m", "15m", "1h", "D", "W", "M"
        count: int = 100,
        end: Optional[datetime] = None,  # tz-aware. None이면 최신.
    ) -> list[Bar]:
        """OHLCV 봉 시계열 조회.

        반환 순서: timestamp 오름차순 (가장 오래된 것이 [0]).
        count 상한은 구현체별 (KIS: 100, 키움: 100~600).
        """
        ...

    # ============================================================
    # 주문
    # ============================================================

    @abstractmethod
    async def place_order(self, request: OrderRequest) -> Order:
        """주문 제출.

        멱등성:
            - request.client_order_id가 24시간 내 동일 키로 제출된 적이 있으면
              기존 주문 객체를 반환한다 (재제출 금지).
            - 구현체는 IdempotencyGuard와 협력해야 한다.

        Raises:
            InvalidOrderError, InsufficientFundsError, SymbolNotFoundError,
            MarketClosedError, OrderRejectedError, DuplicateOrderError,
            AuthenticationError, TransportError, RateLimitError
        """
        ...

    @abstractmethod
    async def cancel_order(self, broker_order_id: str) -> Order:
        """주문 취소.

        - 이미 종결 상태인 주문은 OrderNotFoundError 또는 InvalidOrderError.
        - 부분 체결 상태에서는 잔량만 취소된다.

        Returns:
            취소 처리 후 최신 주문 상태.
        """
        ...

    @abstractmethod
    async def modify_order(
        self,
        broker_order_id: str,
        *,
        new_price: Optional[Decimal] = None,
        new_quantity: Optional[int] = None,
    ) -> Order:
        """주문 정정.

        - new_price, new_quantity 중 하나 이상 지정.
        - 잔량 정정 시 누적 체결분은 유지된다.
        - 시장가 주문은 정정 불가 (구현체에서 InvalidOrderError).
        """
        ...

    @abstractmethod
    async def get_order(self, broker_order_id: str) -> Order:
        """단일 주문 상세 조회.

        Raises:
            OrderNotFoundError
        """
        ...

    @abstractmethod
    async def get_open_orders(
        self,
        symbol: Optional[str] = None,
    ) -> list[Order]:
        """미체결(활성) 주문 목록.

        Args:
            symbol: 지정 시 해당 종목만 필터링.

        Returns:
            status.is_active == True 인 주문만.
        """
        ...

    @abstractmethod
    async def get_orders(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Order]:
        """기간 내 전체 주문 이력 (종결 포함)."""
        ...

    @abstractmethod
    async def get_trades(
        self,
        *,
        start: datetime,
        end: datetime,
        symbol: Optional[str] = None,
    ) -> list[Trade]:
        """기간 내 체결 이력."""
        ...

    # ============================================================
    # 실시간 스트림
    # ============================================================

    @abstractmethod
    def stream_quotes(
        self,
        symbols: list[str],
    ) -> AsyncIterator[Quote]:
        """실시간 시세 구독.

        Yields:
            Quote 이벤트. 구독 종목 중 시세 변동이 있을 때마다 발행.

        구현 요건:
            - 자동 재연결 (지수 백오프)
            - 끊김 후 재구독 자동 복원
            - heartbeat 송수신
            - 다운스트림 처리 지연 시 백프레셔 또는 드롭 정책 명시

        Usage:
            async for quote in broker.stream_quotes(["005930", "000660"]):
                process(quote)
        """
        ...

    @abstractmethod
    def stream_trades(self) -> AsyncIterator[Trade]:
        """본 계좌의 실시간 체결 통보.

        Yields:
            Trade 이벤트. place_order/cancel_order의 후속 체결을 수신.
        """
        ...

    @abstractmethod
    def stream_orders(self) -> AsyncIterator[Order]:
        """본 계좌의 주문 상태 변경 스트림.

        접수, 체결, 취소, 거부 등 상태가 바뀔 때마다 최신 Order 스냅샷 발행.
        """
        ...

    # ============================================================
    # 유틸리티 (기본 구현 제공)
    # ============================================================

    @asynccontextmanager
    async def subscription(
        self,
        symbols: list[str],
    ) -> AsyncIterator[AsyncIterator[Quote]]:
        """구독 컨텍스트 매니저 (편의 메서드).

        Usage:
            async with broker.subscription(["005930"]) as quotes:
                async for q in quotes:
                    ...
            # 컨텍스트 종료 시 자동 unsubscribe
        """
        stream = self.stream_quotes(symbols)
        try:
            yield stream
        finally:
            if hasattr(stream, "aclose"):
                await stream.aclose()  # type: ignore[union-attr]
