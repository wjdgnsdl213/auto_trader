from src.analysis import indicators as ind


def test_rsi_range(ohlcv_df):
    r = ind.rsi(ohlcv_df["close"])
    assert ((r >= 0) & (r <= 100)).all()


def test_atr_positive(ohlcv_df):
    a = ind.atr(ohlcv_df).dropna()
    assert (a > 0).all()


def test_sr_candidates_within_range(ohlcv_df):
    levels = ind.sr_candidates(ohlcv_df)
    assert levels, "S/R 후보가 나와야 함"
    lo, hi = ohlcv_df["low"].min(), ohlcv_df["high"].max()
    for lv in levels:
        assert lo <= lv["price"] <= hi
        assert lv["kind"] in ("support", "resistance")
        assert lv["touches"] >= 1


def test_sr_kind_matches_last_close(ohlcv_df):
    last = ohlcv_df["close"].iloc[-1]
    for lv in ind.sr_candidates(ohlcv_df):
        if lv["kind"] == "support":
            assert lv["price"] < last
        else:
            assert lv["price"] >= last


def test_snapshot_keys(ohlcv_df):
    s = ind.snapshot(ohlcv_df)
    assert {"close", "rsi14", "atr14", "ma50", "volume_ratio"} <= set(s)
