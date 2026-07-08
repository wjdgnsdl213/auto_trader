"""브로커 추상 인터페이스 — 페이퍼/실거래가 동일한 계약을 따른다.

실거래 전환: 이 인터페이스를 ccxt 주문 API로 구현한 LiveBroker를 만들어
오케스트레이터에 주입하면 된다 (전략 코드는 변경 불필요).
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class Broker(ABC):
    @abstractmethod
    def buy(self, symbol: str, qty: float, price: float,
            stop_loss: float | None, take_profit: float | None,
            analysis_id: int | None = None) -> int:
        """시장가 매수. 주문 id 반환."""

    @abstractmethod
    def sell(self, symbol: str, qty: float, price: float,
             stop_loss: float | None, take_profit: float | None,
             analysis_id: int | None = None) -> int:
        """시장가 매도(숏). 주문 id 반환."""

    @abstractmethod
    def check_exits(self, prices: dict[str, float]) -> list[dict]:
        """현재가로 손절/익절 도달한 포지션을 청산. 청산된 주문 목록 반환."""

    @abstractmethod
    def portfolio(self, prices: dict[str, float]) -> dict:
        """{balance, equity, positions: [...], daily_pnl} 반환."""
