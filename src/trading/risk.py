"""리스크 검증 — AI 매매계획이 주문이 되려면 반드시 여기를 통과해야 한다."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    qty: float = 0.0          # 승인 시 주문 수량 (base 통화)
    risk_reward: float = 0.0


class RiskValidator:
    def __init__(self, cfg: dict):
        self.cfg = cfg["risk"]
        self.min_confidence = cfg["ai"]["min_confidence"]

    def validate(self, plan, *, equity: float, open_positions: int,
                 position_value: float, daily_pnl: float,
                 existing_position_value: float = 0.0) -> RiskDecision:
        """plan: TradePlan (action/entry/stop_loss/take_profit/confidence).

        equity: 현재 총자산, position_value: 전체 포지션 평가액 합,
        existing_position_value: 이 심볼에 이미 잡힌 포지션 평가액.
        """
        c = self.cfg
        if plan.action == "hold":
            return RiskDecision(False, "hold 신호")
        if plan.confidence < self.min_confidence:
            return RiskDecision(False, f"확신도 {plan.confidence:.2f} < 기준 {self.min_confidence}")

        # 일일 손실 한도
        if daily_pnl < 0 and abs(daily_pnl) >= equity * c["daily_loss_limit_pct"] / 100:
            return RiskDecision(False, "일일 손실 한도 초과 — 신규 진입 중단")

        if open_positions >= c["max_open_positions"]:
            return RiskDecision(False, f"최대 포지션 수({c['max_open_positions']}) 도달")

        risk_per_unit = abs(plan.entry - plan.stop_loss)
        reward_per_unit = abs(plan.take_profit - plan.entry)
        if risk_per_unit <= 0:
            return RiskDecision(False, "손절 거리 0 — 잘못된 계획")
        rr = reward_per_unit / risk_per_unit
        if rr < c["min_risk_reward"]:
            return RiskDecision(False, f"R:R {rr:.2f} < 최소 {c['min_risk_reward']}")

        # 포지션 사이징: 1회 손실 허용액 / 단위당 리스크
        risk_amount = equity * c["risk_per_trade_pct"] / 100
        qty = risk_amount / risk_per_unit

        # 종목당 최대 배분 제한
        max_value = equity * c["max_position_pct"] / 100 - existing_position_value
        if max_value <= 0:
            return RiskDecision(False, "종목 최대 배분 초과")
        qty = min(qty, max_value / plan.entry)
        min_order_value = c.get("min_order_value", 10)
        if qty * plan.entry < min_order_value:
            return RiskDecision(False, f"주문 금액이 최소치({min_order_value}) 미만")

        return RiskDecision(True, f"승인 (R:R {rr:.2f})", qty=round(qty, 8), risk_reward=rr)
