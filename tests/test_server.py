"""대시보드 서버 엔드포인트 스모크 테스트 — 실제 거래소 네트워크 호출 없이 검증.

/api/analyze는 실제 Claude API 호출이 필요해 제외(다른 테스트들도 AI 호출은 검증하지 않음).
"""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import src.server.app as appmod


class FakeExchange:
    def top_symbols(self, quote, top_n, min_quote_volume):
        return [{"symbol": "BTC/USDT", "quote_volume": 1e9, "last": 60000.0}]

    def ohlcv(self, symbol, timeframe, limit):
        n = 60
        return pd.DataFrame({
            "time": [1700000000 + i * 3600 for i in range(n)],
            "open": [100.0] * n, "high": [101.0] * n, "low": [99.0] * n,
            "close": [100.0] * n, "volume": [10.0] * n,
        })

    def last_price(self, symbol):
        return 100.0

    def timeframe_seconds(self, timeframe):
        return 3600


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "exchange", FakeExchange())
    monkeypatch.setattr(appmod, "db_path", lambda: tmp_path / "test.db")
    monkeypatch.setattr(appmod, "save_config", lambda cfg: None)  # 실제 config.yaml 보호
    return TestClient(appmod.app)


def test_index_serves_html(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "AI Trading" in r.text


def test_get_config(client):
    r = client.get("/api/config")
    assert r.status_code == 200
    body = r.json()
    assert "exchange" in body and "timeframe" in body


def test_symbols_endpoint(client):
    r = client.get("/api/symbols")
    assert r.status_code == 200
    assert "BTC/USDT" in r.json()["symbols"]


def test_ohlcv_endpoint(client):
    r = client.get("/api/ohlcv", params={"symbol": "BTC/USDT"})
    assert r.status_code == 200
    assert len(r.json()) == 60


def test_analysis_history_empty(client):
    r = client.get("/api/analysis/history", params={"symbol": "BTC/USDT"})
    assert r.status_code == 200
    assert r.json() == []


def test_analysis_404_when_missing(client):
    r = client.get("/api/analysis", params={"symbol": "BTC/USDT"})
    assert r.status_code == 404


def test_performance_empty(client):
    r = client.get("/api/performance")
    assert r.status_code == 200
    assert r.json()["total_evaluated"] == 0


def test_performance_windows(client):
    r = client.get("/api/performance/windows")
    assert r.status_code == 200
    assert isinstance(r.json(), dict)


def test_screen_endpoint(client):
    r = client.get("/api/screen")
    assert r.status_code == 200
    assert isinstance(r.json(), list)


def test_screen_presets(client):
    r = client.get("/api/screen/presets")
    assert r.status_code == 200
    assert "default" in r.json()["presets"]


def test_screen_unknown_preset_400(client):
    r = client.get("/api/screen", params={"preset": "does-not-exist"})
    assert r.status_code == 400


def test_portfolio_endpoint(client):
    r = client.get("/api/portfolio")
    assert r.status_code == 200
    assert "equity" in r.json()


def test_orders_endpoint(client):
    r = client.get("/api/orders")
    assert r.status_code == 200
    assert r.json() == []


def test_config_full_get_put_roundtrip(client):
    r = client.get("/api/config/full")
    assert r.status_code == 200
    original = r.json()["risk"]["min_risk_reward"]
    try:
        r2 = client.put("/api/config/full", json={"risk": {"min_risk_reward": 2.0}})
        assert r2.status_code == 200
        assert r2.json()["risk"]["min_risk_reward"] == 2.0
    finally:
        client.put("/api/config/full", json={"risk": {"min_risk_reward": original}})


def test_config_full_rejects_unknown_preset(client):
    r = client.put("/api/config/full", json={"screener": {"active_preset": "no-such-preset"}})
    assert r.status_code == 400


def test_ws_price(client):
    with client.websocket_connect("/ws/price") as ws:
        ws.send_json({"symbol": "BTC/USDT"})
        data = ws.receive_json()
        assert data == {"symbol": "BTC/USDT", "price": 100.0}
