import numpy as np
import pandas as pd
import pytest

from src.config import load_config
from src.data.store import Store


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


@pytest.fixture
def ohlcv_df():
    """지지/저항이 뚜렷한 합성 캔들 300개 — 90~110 사이 사인파."""
    rng = np.random.default_rng(42)
    n = 300
    t = np.arange(n)
    close = 100 + 10 * np.sin(t / 15) + rng.normal(0, 0.5, n)
    high = close + np.abs(rng.normal(0.8, 0.3, n))
    low = close - np.abs(rng.normal(0.8, 0.3, n))
    open_ = close + rng.normal(0, 0.4, n)
    vol = np.abs(rng.normal(1000, 200, n))
    return pd.DataFrame({
        "time": 1700000000 + t * 14400,
        "open": open_, "high": high, "low": low, "close": close, "volume": vol,
    })
