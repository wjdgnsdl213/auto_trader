"""성과 채점 로직 검증 (외부 호출 없음)."""
import pandas as pd

from src.analysis.evaluator import (
    _bucket, _score_directional, _score_hold, compute_stats, evaluate_multi_window,
)


def c(high, low, close):
    return {"high": high, "low": low, "close": close}


BUY = {"action": "buy", "stop_loss": 95.0, "take_profit": 110.0}
SELL = {"action": "sell", "stop_loss": 105.0, "take_profit": 90.0}


def test_buy_take_profit_win():
    # 목표가 110 도달
    outcome, ret = _score_directional(BUY, 100.0, [c(108, 99, 107), c(111, 106, 110)])
    assert outcome == "win"
    assert ret == 10.0  # (110-100)/100


def test_buy_stop_loss_loss():
    outcome, ret = _score_directional(BUY, 100.0, [c(102, 94, 96)])
    assert outcome == "loss"
    assert ret == -5.0


def test_buy_sl_before_tp_when_same_candle():
    # 한 캔들에서 SL·TP 둘 다 닿으면 보수적으로 손절 우선
    outcome, _ = _score_directional(BUY, 100.0, [c(111, 94, 100)])
    assert outcome == "loss"


def test_buy_neither_hit_uses_close():
    outcome, ret = _score_directional(BUY, 100.0, [c(105, 98, 103)])
    assert outcome == "win" and ret == 3.0


def test_sell_take_profit_win():
    outcome, ret = _score_directional(SELL, 100.0, [c(101, 89, 90)])
    assert outcome == "win" and ret == 10.0  # (100-90)/100


def test_sell_stop_loss_loss():
    outcome, ret = _score_directional(SELL, 100.0, [c(106, 99, 105)])
    assert outcome == "loss" and ret == -5.0


def test_hold_within_band_ok():
    outcome, change = _score_hold(100.0, 101.5, band_pct=3.0)
    assert outcome == "hold_ok" and change == 1.5


def test_hold_beyond_band_missed():
    outcome, change = _score_hold(100.0, 106.0, band_pct=3.0)
    assert outcome == "hold_missed" and change == 6.0


def test_confidence_bucket():
    assert _bucket(0.65) == "0.6–0.7"
    assert _bucket(0.75) == "0.7–0.8"
    assert _bucket(0.9) == "0.8+"
    assert _bucket(None) == "?"


def test_compute_stats():
    rows = [
        {"model": "haiku", "outcome": "win", "return_pct": 5.0, "action": "buy", "confidence": 0.75},
        {"model": "haiku", "outcome": "loss", "return_pct": -3.0, "action": "buy", "confidence": 0.65},
        {"model": "haiku", "outcome": "win", "return_pct": 8.0, "action": "sell", "confidence": 0.85},
        {"model": "haiku", "outcome": "hold_ok", "return_pct": 0.5, "action": "hold", "confidence": 0.5},
        {"model": "haiku", "outcome": "hold_missed", "return_pct": 7.0, "action": "hold", "confidence": 0.4},
    ]
    s = compute_stats(rows)
    assert s["trades"] == 3
    assert s["wins"] == 2
    assert s["win_rate"] == round(2 / 3 * 100, 1)
    assert s["avg_return_pct"] == round((5 - 3 + 8) / 3, 3)
    assert s["holds"] == 2
    assert s["hold_accuracy"] == 50.0
    assert s["by_confidence"]["0.8+"]["win_rate"] == 100.0
    assert s["by_model"]["haiku"]["trades"] == 3


def test_compute_stats_empty():
    s = compute_stats([])
    assert s["total_evaluated"] == 0
    assert s["win_rate"] is None


class _FakeExchange:
    """evaluate_multi_window 테스트용 — 고정 캔들만 반환."""
    def __init__(self, candles: pd.DataFrame):
        self._candles = candles

    def timeframe_seconds(self, timeframe: str) -> int:
        return 3600

    def ohlcv_since(self, symbol, timeframe, since_sec, limit=30):
        return self._candles


def test_evaluate_multi_window_scores_each_configured_window(store):
    aid = store.save_analysis(
        "BTC/USDT", "1h", "haiku", [],
        {"action": "buy", "entry": 100.0, "stop_loss": 95.0, "take_profit": 110.0,
         "confidence": 0.7, "rationale": "x"},
        price_at_analysis=100.0,
    )
    store.conn.execute("UPDATE analyses SET created_at=0 WHERE id=?", (aid,))
    store.conn.commit()

    candles = pd.DataFrame([
        {"time": 3600, "open": 100, "high": 108, "low": 99, "close": 107},
        {"time": 7200, "open": 107, "high": 111, "low": 106, "close": 110},
    ])
    cfg = {"performance": {"eval_windows": [2, 5], "hold_band_pct": 3.0}}
    n = evaluate_multi_window(cfg, store, _FakeExchange(candles))
    assert n == 2
    assert store.get_evaluation(aid, 2)["outcome"] == "win"
    assert store.get_evaluation(aid, 5)["outcome"] == "win"


def test_evaluate_multi_window_skips_already_evaluated(store):
    aid = store.save_analysis(
        "BTC/USDT", "1h", "haiku", [],
        {"action": "hold", "confidence": 0.5, "rationale": "x"},
        price_at_analysis=100.0,
    )
    store.conn.execute("UPDATE analyses SET created_at=0 WHERE id=?", (aid,))
    store.conn.commit()
    candles = pd.DataFrame([{"time": 3600, "open": 100, "high": 101, "low": 99, "close": 100.5}])
    cfg = {"performance": {"eval_windows": [1], "hold_band_pct": 3.0}}
    assert evaluate_multi_window(cfg, store, _FakeExchange(candles)) == 1
    assert evaluate_multi_window(cfg, store, _FakeExchange(candles)) == 0  # 이미 채점됨 → 재평가 없음
