"""백테스터 — 워크포워드(구간 분할 학습/검증) 검증."""
import pytest

from src.backtest.backtester import Backtester, walk_forward


def test_backtester_runs_on_synthetic_data(cfg, ohlcv_df):
    r = Backtester(cfg).run(ohlcv_df)
    assert "trades" in r


def test_walk_forward_shape(cfg, ohlcv_df):
    result = walk_forward(cfg, ohlcv_df, n_folds=2, rr_grid=[1.2, 1.5], lookback=40)
    assert result["n_folds"] == 2
    assert len(result["folds"]) == 2
    for f in result["folds"]:
        assert f["chosen_rr"] in (1.2, 1.5)
        assert "total_return_pct" in f["train"]
        assert "total_return_pct" in f["test"]
        assert "detail" not in f["train"] and "detail" not in f["test"]


def test_walk_forward_insufficient_data_raises(cfg, ohlcv_df):
    with pytest.raises(ValueError):
        walk_forward(cfg, ohlcv_df, n_folds=10, lookback=120)
