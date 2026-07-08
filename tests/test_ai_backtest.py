"""AI 실호출 백테스트 — 요청 빌더 검증 (네트워크 호출 없음)."""
import pytest

from src.backtest.ai_backtest import build_batch_requests, TOOL_NAME


def test_build_batch_requests_shape(cfg, ohlcv_df):
    requests, context = build_batch_requests(cfg, "BTC/USDT", "4h", ohlcv_df,
                                              lookback=100, points=10, eval_after=12)
    assert 0 < len(requests) <= 10
    assert len(requests) == len(context)
    ids = [r["custom_id"] for r in requests]
    assert len(ids) == len(set(ids))  # 유니크
    for r in requests:
        assert r["params"]["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
        assert r["params"]["tools"][0]["name"] == TOOL_NAME
        assert r["custom_id"] in context
        c = context[r["custom_id"]]
        assert len(c["future"]) == 12
        assert c["symbol"] == "BTC/USDT"


def test_build_batch_requests_insufficient_data_raises(cfg, ohlcv_df):
    with pytest.raises(ValueError):
        build_batch_requests(cfg, "BTC/USDT", "4h", ohlcv_df,
                             lookback=290, points=5, eval_after=12)
