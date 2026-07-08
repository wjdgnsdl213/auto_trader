"""AI 판단 성과 추적 — 분석 후 N캔들이 지난 뒤 실제 결과로 채점한다.

채점 규칙:
- buy/sell: 평가 구간 캔들에서 목표가(TP)와 손절가(SL) 중 어디에 먼저 닿았는지 판정.
  · TP 먼저 → win, SL 먼저 → loss (한 캔들에서 둘 다 닿으면 보수적으로 SL 우선)
  · 둘 다 안 닿으면 구간 종가 기준 손익 부호로 win/loss.
  수익률은 분석 시점가(price_at_analysis)를 진입으로 보고 계산 (실제 브로커가 시장가 진입하므로).
- hold: 구간 가격 변동폭이 hold_band_pct 이내면 hold_ok(관망이 옳았음),
  넘으면 hold_missed(놓친 움직임 있었음).

수익률은 총수익(수수료 미반영) — "AI 방향 판단의 정확도"를 보기 위한 것.
"""
from __future__ import annotations

import logging

log = logging.getLogger("evaluator")


def _score_directional(plan: dict, entry: float, candles) -> tuple[str, float]:
    """buy/sell 채점. candles: [{high, low, close}, ...] 시간순. (outcome, return_pct)."""
    action = plan["action"]
    sl, tp = plan.get("stop_loss"), plan.get("take_profit")
    for c in candles:
        hi, lo = c["high"], c["low"]
        if action == "buy":
            if sl is not None and lo <= sl:              # 손절 우선(보수적)
                return "loss", (sl - entry) / entry * 100
            if tp is not None and hi >= tp:
                return "win", (tp - entry) / entry * 100
        else:  # sell
            if sl is not None and hi >= sl:
                return "loss", (entry - sl) / entry * 100
            if tp is not None and lo <= tp:
                return "win", (entry - tp) / entry * 100
    # 구간 내 미도달 → 종가 손익으로 판정
    last = candles[-1]["close"]
    ret = (last - entry) / entry * 100 if action == "buy" else (entry - last) / entry * 100
    return ("win" if ret > 0 else "loss"), ret


def _score_hold(entry: float, last_close: float, band_pct: float) -> tuple[str, float]:
    change = (last_close - entry) / entry * 100
    return ("hold_ok" if abs(change) <= band_pct else "hold_missed"), change


def evaluate_pending(cfg: dict, store, exchange) -> int:
    """평가 가능한 분석을 모두 채점. 채점한 건수 반환."""
    perf = cfg.get("performance", {})
    n_candles = perf.get("eval_after_candles", 12)
    band = perf.get("hold_band_pct", 3.0)
    import time as _t

    evaluated = 0
    # 어떤 타임프레임이든, 가장 긴 캔들 기준으로도 충분히 지난 것만 후보로
    now = int(_t.time())
    for a in store.recent_analyses(500):
        if a.get("outcome") is not None:
            continue
        tf = a["timeframe"]
        tf_sec = exchange.timeframe_seconds(tf)
        if now < a["created_at"] + n_candles * tf_sec:
            continue  # 아직 평가 시점 안 됨

        entry = a.get("price_at_analysis") or a["trade_plan"].get("entry")
        if not entry:
            store.set_outcome(a["id"], "no_data", None, None)
            continue
        try:
            df = exchange.ohlcv_since(a["symbol"], tf, a["created_at"] + 1, n_candles + 2)
        except Exception as e:
            log.warning("%s 캔들 조회 실패: %s", a["symbol"], e)
            continue
        candles = df.to_dict("records")
        if not candles:
            store.set_outcome(a["id"], "no_data", None, None)
            continue

        plan = a["trade_plan"]
        last_close = float(candles[-1]["close"])
        if plan["action"] == "hold":
            outcome, ret = _score_hold(float(entry), last_close, band)
        else:
            outcome, ret = _score_directional(plan, float(entry), candles)
        store.set_outcome(a["id"], outcome, round(ret, 3), last_close)
        evaluated += 1
        log.info("평가 #%d %s %s → %s (%.2f%%)", a["id"], a["symbol"],
                 plan["action"], outcome, ret)
    return evaluated


def evaluate_multi_window(cfg: dict, store, exchange) -> int:
    """설정된 여러 채점창(단기/중기 분리)으로 추가 평가. evaluate_pending과 별개 테이블(evaluations)에 기록.

    performance.eval_windows가 없으면 eval_after_candles 하나만 사용(evaluate_pending과 중복되지만
    무해하며, eval_windows 미설정 환경에서도 동일 인터페이스로 조회 가능해진다).
    """
    perf = cfg.get("performance", {})
    windows = perf.get("eval_windows") or [perf.get("eval_after_candles", 12)]
    band = perf.get("hold_band_pct", 3.0)
    import time as _t

    evaluated = 0
    now = int(_t.time())
    for a in store.recent_analyses(500):
        tf = a["timeframe"]
        tf_sec = exchange.timeframe_seconds(tf)
        entry = a.get("price_at_analysis") or a["trade_plan"].get("entry")
        if not entry:
            continue
        for w in windows:
            if now < a["created_at"] + w * tf_sec:
                continue  # 아직 이 창의 평가 시점 안 됨
            if store.get_evaluation(a["id"], w) is not None:
                continue  # 이미 채점됨
            try:
                df = exchange.ohlcv_since(a["symbol"], tf, a["created_at"] + 1, w + 2)
            except Exception as e:
                log.warning("%s 캔들 조회 실패(window=%d): %s", a["symbol"], w, e)
                continue
            candles = df.to_dict("records")
            if not candles:
                store.set_evaluation(a["id"], w, "no_data", None, None)
                continue
            plan = a["trade_plan"]
            last_close = float(candles[-1]["close"])
            if plan["action"] == "hold":
                outcome, ret = _score_hold(float(entry), last_close, band)
            else:
                outcome, ret = _score_directional(plan, float(entry), candles)
            store.set_evaluation(a["id"], w, outcome, round(ret, 3), last_close)
            evaluated += 1
    return evaluated


def _bucket(conf: float | None) -> str:
    if conf is None:
        return "?"
    if conf < 0.7:
        return "0.6–0.7"
    if conf < 0.8:
        return "0.7–0.8"
    return "0.8+"


def compute_stats(rows: list[dict]) -> dict:
    """performance_rows() 결과를 집계."""
    trades = [r for r in rows if r["outcome"] in ("win", "loss")]
    holds = [r for r in rows if r["outcome"] in ("hold_ok", "hold_missed")]
    wins = [r for r in trades if r["outcome"] == "win"]

    def wr(ts):
        t = [r for r in ts if r["outcome"] in ("win", "loss")]
        w = [r for r in t if r["outcome"] == "win"]
        return round(len(w) / len(t) * 100, 1) if t else None

    by_conf = {}
    for b in ("0.6–0.7", "0.7–0.8", "0.8+", "?"):
        sub = [r for r in trades if _bucket(r["confidence"]) == b]
        if sub:
            by_conf[b] = {"trades": len(sub), "win_rate": wr(sub)}
    by_model = {}
    for m in {r["model"] for r in trades}:
        sub = [r for r in trades if r["model"] == m]
        by_model[m] = {"trades": len(sub), "win_rate": wr(sub)}
    by_prompt_version = {}
    for v in {r.get("prompt_version") for r in trades if r.get("prompt_version")}:
        sub = [r for r in trades if r.get("prompt_version") == v]
        by_prompt_version[v] = {"trades": len(sub), "win_rate": wr(sub)}

    return {
        "total_evaluated": len(rows),
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(trades) - len(wins),
        "win_rate": wr(trades),
        "avg_return_pct": round(sum(r["return_pct"] for r in trades) / len(trades), 3)
                          if trades else None,
        "holds": len(holds),
        "hold_accuracy": round(
            sum(1 for r in holds if r["outcome"] == "hold_ok") / len(holds) * 100, 1)
            if holds else None,
        "by_confidence": by_conf,
        "by_model": by_model,
        "by_prompt_version": by_prompt_version,
    }
