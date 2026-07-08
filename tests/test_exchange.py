"""Exchange._retry — ccxt 레이트리밋/네트워크 오류 백오프 검증 (실제 API 호출 없음)."""
import ccxt
import pytest

import src.data.exchange as exch_mod
from src.data.exchange import Exchange


@pytest.fixture
def exchange(monkeypatch):
    monkeypatch.setattr(exch_mod.time, "sleep", lambda s: None)  # 실제 대기 없이 테스트
    return Exchange("binance", max_retries=3, retry_base_delay=0.01)


def test_retry_succeeds_after_transient_failures(exchange):
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ccxt.NetworkError("일시적 오류")
        return "ok"

    assert exchange._retry(flaky) == "ok"
    assert calls["n"] == 3


def test_retry_raises_after_exhausting_attempts(exchange):
    def always_fails():
        raise ccxt.RateLimitExceeded("레이트리밋")

    with pytest.raises(ccxt.RateLimitExceeded):
        exchange._retry(always_fails)


def test_retry_does_not_swallow_other_exceptions(exchange):
    def bad_symbol():
        raise ccxt.BadSymbol("잘못된 심볼")

    with pytest.raises(ccxt.BadSymbol):
        exchange._retry(bad_symbol)
