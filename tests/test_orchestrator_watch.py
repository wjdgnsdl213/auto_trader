"""감시 레벨 재분석 트리거 로직 검증 (순수 함수, 거래소/AI 의존성 없음)."""
from src.orchestrator import Orchestrator, _triggered_watch_targets


def make_candidate(symbol="BTC/USDT", created_at=0, levels=None):
    return {
        "symbol": symbol, "created_at": created_at,
        "watch_levels": levels or [{"price": 60000.0, "note": "지지 반등 시 매수"}],
    }


def test_touch_within_tolerance_triggers():
    candidates = [make_candidate()]
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.003, cooldown_sec=0,
        price_fn=lambda s: 60100.0)  # 60000 대비 +0.17%, 0.3% 이내
    assert len(result) == 1
    assert result[0]["symbol"] == "BTC/USDT"
    assert result[0]["level"]["price"] == 60000.0


def test_price_far_from_level_does_not_trigger():
    candidates = [make_candidate()]
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.003, cooldown_sec=0,
        price_fn=lambda s: 65000.0)  # 60000 대비 +8%
    assert result == []


def test_cooldown_blocks_recent_analysis():
    candidates = [make_candidate(created_at=990)]
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.01, cooldown_sec=900,  # 15분 쿨다운, 10초 전 분석
        price_fn=lambda s: 60000.0)
    assert result == []


def test_cooldown_elapsed_allows_trigger():
    candidates = [make_candidate(created_at=0)]
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.01, cooldown_sec=900,  # 쿨다운 지남
        price_fn=lambda s: 60000.0)
    assert len(result) == 1


def test_multiple_levels_only_first_match_returned_per_symbol():
    candidates = [make_candidate(levels=[
        {"price": 60000.0, "note": "지지"}, {"price": 60050.0, "note": "또다른 레벨"},
    ])]
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.01, cooldown_sec=0,
        price_fn=lambda s: 60020.0)  # 두 레벨 모두 근접
    assert len(result) == 1  # 종목당 하나만


def test_price_fn_exception_is_skipped_not_raised():
    candidates = [make_candidate()]

    def broken_price_fn(symbol):
        raise RuntimeError("네트워크 오류")

    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.01, cooldown_sec=0, price_fn=broken_price_fn)
    assert result == []


def test_multiple_symbols_independent():
    candidates = [
        make_candidate(symbol="BTC/USDT", levels=[{"price": 60000.0, "note": "a"}]),
        make_candidate(symbol="ETH/USDT", levels=[{"price": 3000.0, "note": "b"}]),
    ]
    prices = {"BTC/USDT": 60010.0, "ETH/USDT": 5000.0}
    result = _triggered_watch_targets(
        candidates, now=1000, touch_pct=0.01, cooldown_sec=0, price_fn=lambda s: prices[s])
    symbols = {r["symbol"] for r in result}
    assert symbols == {"BTC/USDT"}


# ── Orchestrator 실시간(웹소켓) 이벤트 처리 메서드 ────────────────
# PriceStream이 틱을 넘겨줄 때 호출되는 메서드들 — 거래소 REST/AI 호출 없이 store_path에
# 바인딩된 Orchestrator로 직접 검증한다(가격은 인자로 주입되므로 네트워크 불필요).

def _make_orch(cfg, tmp_path, monkeypatch):
    orch = Orchestrator(cfg, trade=True, store_path=tmp_path / "test.db")
    monkeypatch.setattr(orch.notifier, "send", lambda *a, **kw: None)
    return orch


def test_check_exits_for_closes_matching_symbol(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.store.open_order("BTC/USDT", "buy", 0.1, 60000, 58000, 65000)
    closed = orch.check_exits_for("BTC/USDT", 57000.0)  # 손절가 아래로 하락
    assert len(closed) == 1
    assert closed[0]["close_reason"] == "stop_loss"
    assert orch.store.open_orders() == []


def test_check_exits_for_no_trigger_when_price_in_range(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.store.open_order("BTC/USDT", "buy", 0.1, 60000, 58000, 65000)
    closed = orch.check_exits_for("BTC/USDT", 61000.0)
    assert closed == []
    assert len(orch.store.open_orders()) == 1


def test_watch_symbols_includes_open_positions_and_hold_watch_levels(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.store.open_order("BTC/USDT", "buy", 0.1, 60000, 58000, 65000)
    orch.store.save_analysis("ETH/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "hold"},
                             watch_levels=[{"price": 3000.0, "note": "지지"}])
    orch.store.save_analysis("SOL/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "buy"})
    assert orch.watch_symbols() == {"BTC/USDT", "ETH/USDT"}


def test_maybe_reanalyze_false_without_hold_analysis(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    assert orch.maybe_reanalyze("BTC/USDT", 60000.0) is False


def test_maybe_reanalyze_false_when_watch_levels_disabled(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.cfg["ai"]["watch_levels_enabled"] = False
    orch.store.save_analysis("BTC/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "hold"},
                             watch_levels=[{"price": 60000.0, "note": "지지"}])
    assert orch.maybe_reanalyze("BTC/USDT", 60000.0) is False


def test_maybe_reanalyze_triggers_and_calls_process(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.cfg["ai"]["watch_level_cooldown_minutes"] = 0  # 방금 분석했어도 쿨다운 없이 트리거되게
    orch.store.save_analysis("BTC/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "hold"},
                             watch_levels=[{"price": 60000.0, "note": "지지"}])
    calls = []
    monkeypatch.setattr(orch, "_process", lambda symbol: calls.append(symbol))
    result = orch.maybe_reanalyze("BTC/USDT", 60010.0)  # 0.3% 이내
    assert result is True
    assert calls == ["BTC/USDT"]


def test_maybe_reanalyze_blocked_by_cooldown_right_after_analysis(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    # 기본 쿨다운(15분) — 방금 분석 직후라 재분석하지 않아야 함
    orch.store.save_analysis("BTC/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "hold"},
                             watch_levels=[{"price": 60000.0, "note": "지지"}])
    calls = []
    monkeypatch.setattr(orch, "_process", lambda symbol: calls.append(symbol))
    assert orch.maybe_reanalyze("BTC/USDT", 60000.0) is False
    assert calls == []


def test_maybe_reanalyze_false_when_price_far_from_level(cfg, tmp_path, monkeypatch):
    orch = _make_orch(cfg, tmp_path, monkeypatch)
    orch.cfg["ai"]["watch_level_cooldown_minutes"] = 0
    orch.store.save_analysis("BTC/USDT", cfg["timeframe"], "m", drawings=[], trade_plan={"action": "hold"},
                             watch_levels=[{"price": 60000.0, "note": "지지"}])
    assert orch.maybe_reanalyze("BTC/USDT", 70000.0) is False
