"""페이퍼 브로커 — 실시간 시세 기반 모의 체결. 상태는 SQLite에 영속화."""
from __future__ import annotations

import time

from ..data.store import Store
from .broker_base import Broker


class PaperBroker(Broker):
    def __init__(self, cfg: dict, store: Store):
        self.store = store
        p = cfg["paper"]
        self.fee = p["fee_pct"] / 100
        self.slippage = p["slippage_pct"] / 100
        self.trailing_pct = p.get("trailing_pct", 0) / 100
        self.partial_tp_pct = min(p.get("partial_tp_pct", 0) / 100, 0.99)
        if store.kv_get("balance") is None:
            store.kv_set("balance", str(float(p["initial_balance"])))

    # ── 잔고 ─────────────────────────────────────────────────
    @property
    def balance(self) -> float:
        return float(self.store.kv_get("balance"))

    def _set_balance(self, v: float):
        self.store.kv_set("balance", str(v))

    # ── 주문 ─────────────────────────────────────────────────
    def _fill_price(self, price: float, side: str) -> float:
        slip = 1 + self.slippage if side == "buy" else 1 - self.slippage
        return price * slip

    def buy(self, symbol, qty, price, stop_loss, take_profit, analysis_id=None) -> int:
        fill = self._fill_price(price, "buy")
        cost = qty * fill * (1 + self.fee)
        if cost > self.balance:
            raise ValueError(f"잔고 부족: 필요 {cost:.2f}, 보유 {self.balance:.2f}")
        self._set_balance(self.balance - cost)
        return self.store.open_order(symbol, "buy", qty, fill, stop_loss, take_profit, analysis_id)

    def sell(self, symbol, qty, price, stop_loss, take_profit, analysis_id=None) -> int:
        # 현물 페이퍼 계정에서는 숏도 마진 차감 방식으로 단순화 (진입가만큼 증거금)
        fill = self._fill_price(price, "sell")
        margin = qty * fill * (1 + self.fee)
        if margin > self.balance:
            raise ValueError(f"잔고 부족: 필요 {margin:.2f}, 보유 {self.balance:.2f}")
        self._set_balance(self.balance - margin)
        return self.store.open_order(symbol, "sell", qty, fill, stop_loss, take_profit, analysis_id)

    def close(self, order: dict, price: float, reason: str):
        side = order["side"]
        fill = self._fill_price(price, "sell" if side == "buy" else "buy")
        qty = order["qty"]
        if side == "buy":
            pnl = (fill - order["entry"]) * qty - fill * qty * self.fee
            proceeds = order["entry"] * qty + pnl
        else:
            pnl = (order["entry"] - fill) * qty - fill * qty * self.fee
            proceeds = order["entry"] * qty + pnl
        self._set_balance(self.balance + proceeds)
        self.store.close_order(order["id"], fill, pnl, reason)

    # ── 손절/익절 감시 ───────────────────────────────────────
    def _update_trailing(self, o: dict, price: float):
        """유리한 방향 극값 갱신 + (활성 시) 극값 대비 trailing_pct만큼 손절 이동."""
        peak = o.get("peak_price") or o["entry"]
        peak = max(peak, price) if o["side"] == "buy" else min(peak, price)
        if peak != o.get("peak_price"):
            self.store.update_peak(o["id"], peak)
            o["peak_price"] = peak
        if not self.trailing_pct:
            return
        if o["side"] == "buy":
            trail_stop = peak * (1 - self.trailing_pct)
            if o["stop_loss"] is None or trail_stop > o["stop_loss"]:
                self.store.update_stop(o["id"], trail_stop)
                o["stop_loss"] = trail_stop
        else:
            trail_stop = peak * (1 + self.trailing_pct)
            if o["stop_loss"] is None or trail_stop < o["stop_loss"]:
                self.store.update_stop(o["id"], trail_stop)
                o["stop_loss"] = trail_stop

    def _partial_take_profit(self, o: dict, price: float):
        """목표가 도달 시 partial_tp_pct만큼만 청산, 손절을 본전으로 이동."""
        close_qty = o["qty"] * self.partial_tp_pct
        remaining_qty = o["qty"] - close_qty
        fill = self._fill_price(price, "sell" if o["side"] == "buy" else "buy")
        if o["side"] == "buy":
            pnl = (fill - o["entry"]) * close_qty - fill * close_qty * self.fee
        else:
            pnl = (o["entry"] - fill) * close_qty - fill * close_qty * self.fee
        proceeds = o["entry"] * close_qty + pnl
        self._set_balance(self.balance + proceeds)
        self.store.partial_close_order(o["id"], remaining_qty, pnl,
                                       new_stop_loss=o["entry"], new_take_profit=None)

    def check_exits(self, prices: dict[str, float]) -> list[dict]:
        closed = []
        for o in self.store.open_orders():
            p = prices.get(o["symbol"])
            if p is None:
                continue
            self._update_trailing(o, p)

            reason = None
            if o["side"] == "buy":
                if o["stop_loss"] and p <= o["stop_loss"]:
                    reason = "stop_loss"
                elif o["take_profit"] and p >= o["take_profit"]:
                    reason = "take_profit"
            else:
                if o["stop_loss"] and p >= o["stop_loss"]:
                    reason = "stop_loss"
                elif o["take_profit"] and p <= o["take_profit"]:
                    reason = "take_profit"

            if reason == "take_profit" and self.partial_tp_pct and not o.get("partial_pnl"):
                self._partial_take_profit(o, p)
                continue
            if reason:
                self.close(o, p, reason)
                o["close_reason"] = reason
                closed.append(o)
        return closed

    # ── 포트폴리오 ───────────────────────────────────────────
    def portfolio(self, prices: dict[str, float]) -> dict:
        positions = []
        pos_value = 0.0
        for o in self.store.open_orders():
            p = prices.get(o["symbol"], o["entry"])
            if o["side"] == "buy":
                value = o["qty"] * p
                upnl = (p - o["entry"]) * o["qty"]
            else:
                value = o["qty"] * o["entry"]  # 증거금 기준
                upnl = (o["entry"] - p) * o["qty"]
            pos_value += value
            positions.append({**o, "last_price": p, "unrealized_pnl": upnl, "value": value})
        day_start = int(time.time()) - 86400
        daily_pnl = self.store.closed_pnl_since(day_start)
        equity = self.balance + pos_value
        return {"balance": self.balance, "equity": equity, "positions": positions,
                "position_value": pos_value, "daily_pnl": daily_pnl}
