"""백테스터 — AI 전략의 핵심 로직(지지선 반등 매수)을 과거 데이터로 검증.

AI를 캔들마다 호출할 수 없으므로, 전략의 규칙 부분을 결정적으로 재현한다:
  진입: 저가가 지지선(스윙 클러스터)에 근접(0.5*ATR)하고 종가가 지지선 위 + RSI 필터
  손절: 지지선 - 1*ATR / 목표: 진입 + 리스크*min_risk_reward
수수료·슬리피지 반영, 리포트: 거래수/승률/총수익률/MDD/평균 R.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

import pandas as pd

from ..analysis import indicators as ind


@dataclass
class Trade:
    entry_time: int
    entry: float
    stop: float
    target: float
    exit_time: int = 0
    exit: float = 0.0
    pnl_pct: float = 0.0
    result: str = ""


class Backtester:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.fee = cfg["paper"]["fee_pct"] / 100
        self.slip = cfg["paper"]["slippage_pct"] / 100
        self.rr = cfg["risk"]["min_risk_reward"]
        sc = cfg["screener"]
        cond = sc["presets"][sc.get("active_preset", "default")]
        self.rsi_min = cond["rsi_min"]
        self.rsi_max = cond["rsi_max"]

    def run(self, df: pd.DataFrame, lookback: int = 120) -> dict:
        rsi = ind.rsi(df["close"])
        atr = ind.atr(df)
        trades: list[Trade] = []
        open_trade: Trade | None = None

        for i in range(lookback, len(df)):
            row = df.iloc[i]
            # 진행 중인 트레이드의 손절/익절 판정 (해당 캔들 고저 기준)
            if open_trade:
                t = open_trade
                if row["low"] <= t.stop:
                    t.exit, t.result = t.stop, "stop_loss"
                elif row["high"] >= t.target:
                    t.exit, t.result = t.target, "take_profit"
                if t.result:
                    t.exit_time = int(row["time"])
                    exit_price = t.exit * (1 - self.slip)
                    entry_price = t.entry * (1 + self.slip)
                    t.pnl_pct = (exit_price / entry_price - 1 - 2 * self.fee) * 100
                    trades.append(t)
                    open_trade = None
                continue

            # 신규 진입 판정
            if not (self.rsi_min <= rsi.iloc[i] <= self.rsi_max):
                continue
            window = df.iloc[i - lookback:i]
            a = float(atr.iloc[i])
            if not a or a != a:
                continue
            supports = [lv for lv in ind.sr_candidates(window)
                        if lv["kind"] == "support" and lv["touches"] >= 2]
            for lv in supports:
                s = lv["price"]
                if row["low"] <= s + 0.5 * a and row["close"] > s:
                    entry = float(row["close"])
                    stop = s - a
                    if stop >= entry:
                        continue
                    target = entry + (entry - stop) * self.rr
                    open_trade = Trade(int(row["time"]), entry, stop, target)
                    break

        return self._report(trades)

    def _report(self, trades: list[Trade]) -> dict:
        if not trades:
            return {"trades": 0, "win_rate_pct": None, "total_return_pct": 0.0,
                    "max_drawdown_pct": 0.0, "avg_pnl_pct": None, "detail": [],
                    "message": "거래 없음 — 조건을 완화해보세요"}
        wins = [t for t in trades if t.pnl_pct > 0]
        equity, peak, mdd = 1.0, 1.0, 0.0
        for t in trades:
            equity *= 1 + t.pnl_pct / 100
            peak = max(peak, equity)
            mdd = max(mdd, (peak - equity) / peak)
        return {
            "trades": len(trades),
            "win_rate_pct": round(len(wins) / len(trades) * 100, 1),
            "total_return_pct": round((equity - 1) * 100, 2),
            "max_drawdown_pct": round(mdd * 100, 2),
            "avg_pnl_pct": round(sum(t.pnl_pct for t in trades) / len(trades), 3),
            "detail": [t.__dict__ for t in trades],
        }


def walk_forward(cfg: dict, df: pd.DataFrame, n_folds: int = 4,
                 rr_grid: list[float] | None = None, lookback: int = 120) -> dict:
    """구간을 n_folds+1개로 나눠 순차적으로 학습(파라미터 탐색) → 검증(다음 구간)한다.

    각 학습 구간에서 min_risk_reward 후보들을 시도해 총수익률이 가장 좋은 값을 고르고,
    그 값을 곧바로 다음(미래) 구간에 적용해 검증한다. 학습 구간 성과와 검증 구간 성과의
    격차가 크면 과최적화 신호로 볼 수 있다.
    """
    rr_grid = rr_grid or [1.2, 1.5, 2.0, 2.5, 3.0]
    n = len(df)
    chunk = n // (n_folds + 1)
    if chunk <= lookback:
        raise ValueError(f"데이터 부족: 폴드당 {chunk}개 캔들인데 lookback={lookback} 필요")

    folds = []
    for k in range(n_folds):
        train_df = df.iloc[k * chunk: (k + 1) * chunk].reset_index(drop=True)
        test_df = df.iloc[(k + 1) * chunk: (k + 2) * chunk].reset_index(drop=True)

        best_rr, best_return = rr_grid[0], -float("inf")
        for rr in rr_grid:
            c = copy.deepcopy(cfg)
            c["risk"]["min_risk_reward"] = rr
            r = Backtester(c).run(train_df, lookback=lookback)
            if not r.get("trades"):
                continue
            if r["total_return_pct"] > best_return:
                best_return, best_rr = r["total_return_pct"], rr

        c = copy.deepcopy(cfg)
        c["risk"]["min_risk_reward"] = best_rr
        train_report = Backtester(c).run(train_df, lookback=lookback)
        test_report = Backtester(c).run(test_df, lookback=lookback)
        train_report.pop("detail", None)
        test_report.pop("detail", None)
        folds.append({"fold": k, "chosen_rr": best_rr, "train": train_report, "test": test_report})

    tested = [f["test"] for f in folds if f["test"].get("trades")]
    return {
        "folds": folds,
        "n_folds": n_folds,
        "avg_test_return_pct": round(sum(f["total_return_pct"] for f in tested) / len(tested), 2)
                              if tested else None,
        "avg_test_win_rate_pct": round(sum(f["win_rate_pct"] for f in tested) / len(tested), 1)
                                if tested else None,
    }
