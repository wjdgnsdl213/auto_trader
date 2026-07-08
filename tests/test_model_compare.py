"""모델 비교 그룹 제출/조회 로직 검증 (배치 API 호출은 monkeypatch로 대체)."""
import src.backtest.model_compare as mc


def test_submit_group_and_compare_roundtrip(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(mc, "db_path", lambda: tmp_path / "trading.db")

    def fake_submit(c, symbol, timeframe, lookback, points, eval_after, candles_limit):
        return f"batch-{c['ai']['model']}", points

    def fake_collect(batch_id):
        return {"done": True, "n": 5, "errors": 0,
                "stats": {"trades": 5, "win_rate": 60.0, "avg_return_pct": 1.2, "hold_accuracy": None}}

    monkeypatch.setattr(mc, "submit", fake_submit)
    monkeypatch.setattr(mc, "collect", fake_collect)

    group_id = mc.submit_group(cfg, "BTC/USDT", ["claude-haiku-4-5", "claude-sonnet-5"], points=5)
    result = mc.compare_group(group_id)

    assert set(result) == {"claude-haiku-4-5", "claude-sonnet-5"}
    assert result["claude-haiku-4-5"]["stats"]["win_rate"] == 60.0
    assert result["claude-sonnet-5"]["done"] is True
