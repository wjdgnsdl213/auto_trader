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


@pytest.fixture
def profile_client(tmp_path, monkeypatch):
    """프로필 CRUD/전환 테스트용 — profile_registry가 tmp_path 레지스트리를 가리키도록 패치."""
    from src.data.profiles import ProfileRegistry
    monkeypatch.setattr(appmod, "exchange", FakeExchange())
    monkeypatch.setattr(appmod, "save_config", lambda cfg: None)
    monkeypatch.setattr(appmod, "profile_registry", lambda: ProfileRegistry(tmp_path, lambda: 10000.0))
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


def test_config_full_includes_ai_strategy(client):
    r = client.get("/api/config/full")
    assert r.status_code == 200
    assert "strategy" in r.json()["ai"]


def test_config_full_put_strategy_roundtrip(client):
    original = client.get("/api/config/full").json()["ai"]["strategy"]
    try:
        r = client.put("/api/config/full", json={"ai": {"strategy": "ict"}})
        assert r.status_code == 200
        assert r.json()["ai"]["strategy"] == "ict"
    finally:
        client.put("/api/config/full", json={"ai": {"strategy": original}})


def test_config_full_rejects_unknown_strategy(client):
    r = client.put("/api/config/full", json={"ai": {"strategy": "no-such-strategy"}})
    assert r.status_code == 400


def test_strategies_endpoint(client):
    r = client.get("/api/strategies")
    assert r.status_code == 200
    body = r.json()
    names = {s["name"] for s in body["strategies"]}
    assert {"default", "ict"} <= names
    assert body["active"] in names


def test_ws_price(client):
    with client.websocket_connect("/ws/price") as ws:
        ws.send_json({"symbol": "BTC/USDT"})
        data = ws.receive_json()
        assert data == {"symbol": "BTC/USDT", "price": 100.0}


# ── 모의투자 버전(프로필) ────────────────────────────────────

def test_profiles_list_has_default(profile_client):
    r = profile_client.get("/api/profiles")
    assert r.status_code == 200
    profiles = r.json()
    assert len(profiles) == 1
    assert profiles[0]["name"] == "default"
    assert profiles[0]["active"] is True


def test_profiles_create_and_switch(profile_client):
    r = profile_client.post("/api/profiles", json={"label": "모의투자2", "initial_balance": 5000})
    assert r.status_code == 200
    name = r.json()["name"]

    r2 = profile_client.put("/api/profiles/active", json={"name": name})
    assert r2.status_code == 200

    profiles = profile_client.get("/api/profiles").json()
    active = [p for p in profiles if p["active"]][0]
    assert active["name"] == name
    assert active["initial_balance"] == 5000


def test_profiles_create_rejects_non_positive_balance(profile_client):
    r = profile_client.post("/api/profiles", json={"label": "x", "initial_balance": 0})
    assert r.status_code == 400


def test_profiles_switch_unknown_404(profile_client):
    r = profile_client.put("/api/profiles/active", json={"name": "no-such-profile"})
    assert r.status_code == 404


def test_profiles_delete_active_conflict(profile_client):
    r = profile_client.delete("/api/profiles/default")
    assert r.status_code == 409


def test_profiles_delete_non_active_ok(profile_client):
    name = profile_client.post(
        "/api/profiles", json={"label": "모의투자2", "initial_balance": 5000}).json()["name"]
    r = profile_client.delete(f"/api/profiles/{name}")
    assert r.status_code == 200
    remaining = {p["name"] for p in profile_client.get("/api/profiles").json()}
    assert name not in remaining


def test_profiles_list_includes_strategy(profile_client):
    r = profile_client.get("/api/profiles")
    assert r.json()[0]["strategy"] == "default"


def test_profiles_create_with_strategy(profile_client):
    r = profile_client.post(
        "/api/profiles", json={"label": "ICT", "initial_balance": 5000, "strategy": "ict"})
    assert r.status_code == 200
    name = r.json()["name"]
    profiles = {p["name"]: p for p in profile_client.get("/api/profiles").json()}
    assert profiles[name]["strategy"] == "ict"


def test_profiles_create_rejects_unknown_strategy(profile_client):
    r = profile_client.post(
        "/api/profiles", json={"label": "x", "initial_balance": 100, "strategy": "no-such-strategy"})
    assert r.status_code == 400


def test_profile_strategy_update(profile_client):
    name = profile_client.post(
        "/api/profiles", json={"label": "y", "initial_balance": 100}).json()["name"]
    r = profile_client.put(f"/api/profiles/{name}/strategy", json={"strategy": "ict"})
    assert r.status_code == 200
    profiles = {p["name"]: p for p in profile_client.get("/api/profiles").json()}
    assert profiles[name]["strategy"] == "ict"


def test_profile_strategy_update_rejects_unknown(profile_client):
    r = profile_client.put("/api/profiles/default/strategy", json={"strategy": "no-such-strategy"})
    assert r.status_code == 400


def test_profile_strategy_update_unknown_profile_404(profile_client):
    r = profile_client.put("/api/profiles/no-such-profile/strategy", json={"strategy": "ict"})
    assert r.status_code == 404


def test_profiles_compare_shape(profile_client):
    r = profile_client.get("/api/profiles/compare")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["name"] == "default"
    assert "return_pct" in rows[0] and "equity" in rows[0]
    assert rows[0]["running"] is False


def test_profiles_compare_sorted_by_return(profile_client):
    profile_client.post("/api/profiles", json={"label": "y", "initial_balance": 100})
    r = profile_client.get("/api/profiles/compare")
    rows = r.json()
    assert len(rows) == 2
    returns = [row["return_pct"] for row in rows]
    assert returns == sorted(returns, reverse=True)


# ── 대시보드 자동매매 시작/정지 (프로필별 다중 러너) ─────────

@pytest.fixture
def orchestrator_client(client, monkeypatch, tmp_path):
    import src.orchestrator as orch_mod
    import src.server.price_stream as price_stream_mod
    from src.data.profiles import ProfileRegistry

    class FakeOrchestrator:
        calls = []

        def __init__(self, cfg, trade=True, screener_preset=None, store_path=None):
            self.trade = trade

        def run_cycle(self):
            FakeOrchestrator.calls.append(("cycle", self.trade))

        def check_exits(self):
            FakeOrchestrator.calls.append(("watch", self.trade))

        def watch_symbols(self):
            return set()

        def check_exits_for(self, symbol, price):
            return []

        def maybe_reanalyze(self, symbol, price):
            return False

    class FakePriceStream:
        """실제 웹소켓/네트워크 없이 다중 러너 로직만 검증하기 위한 더미 — 아무 것도 하지 않는다."""

        def subscribe(self, profile, symbols, queue):
            pass

        def update_symbols(self, profile, symbols):
            pass

        def unsubscribe(self, profile):
            pass

        def get_price(self, symbol):
            return None

    FakeOrchestrator.calls = []
    monkeypatch.setattr(orch_mod, "Orchestrator", FakeOrchestrator)
    monkeypatch.setattr(orch_mod, "db_path", lambda: tmp_path / "test.db")
    monkeypatch.setattr(price_stream_mod, "get_stream", lambda: FakePriceStream())
    # profile_registry()는 PidLock 이름/상태 표시용으로 활성 프로필을 조회하므로
    # 실제 프로젝트의 data/profiles.json을 건드리지 않도록 tmp_path로 격리
    monkeypatch.setattr(appmod, "profile_registry", lambda: ProfileRegistry(tmp_path, lambda: 10000.0))
    client._fake_orchestrator = FakeOrchestrator
    yield client
    # 테스트가 실패해도 다음 테스트에 러너 상태가 새지 않도록 정리
    with appmod._runners_lock:
        states = list(appmod._runners.values())
    for state in states:
        state["stop"].set()
        try:
            state["queue"].put_nowait(("__stop__",))
        except Exception:
            pass
    _wait_for(lambda: not appmod._runners, timeout=2.0)
    with appmod._runners_lock:
        appmod._runners.clear()


def _wait_for(predicate, timeout=2.0):
    import time as _time
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        if predicate():
            return True
        _time.sleep(0.05)
    return False


def _runner_status(client, profile="default"):
    body = client.get("/api/orchestrator/status").json()
    for r in body["runners"]:
        if r["profile"] == profile:
            return r
    return None


def test_orchestrator_start_runs_cycle_and_reports_status(orchestrator_client):
    r = orchestrator_client.post("/api/orchestrator/start", json={"trade": True})
    assert r.status_code == 200
    assert r.json()["running"] is True

    fake = orchestrator_client._fake_orchestrator
    assert _wait_for(lambda: len(fake.calls) >= 1)
    assert fake.calls[0] == ("cycle", True)

    runner = _runner_status(orchestrator_client)
    assert runner is not None
    assert runner["running"] is True
    assert runner["cycles_done"] >= 1


def test_orchestrator_start_twice_conflicts(orchestrator_client):
    r1 = orchestrator_client.post("/api/orchestrator/start", json={"trade": False})
    assert r1.status_code == 200
    r2 = orchestrator_client.post("/api/orchestrator/start", json={"trade": False})
    assert r2.status_code == 409


def test_orchestrator_stop(orchestrator_client):
    orchestrator_client.post("/api/orchestrator/start", json={"trade": False})
    assert _wait_for(lambda: (_runner_status(orchestrator_client) or {}).get("cycles_done", 0) >= 1)

    r = orchestrator_client.post("/api/orchestrator/stop")
    assert r.status_code == 200
    assert _wait_for(lambda: _runner_status(orchestrator_client) is None)


def test_orchestrator_stop_when_not_running_409(orchestrator_client):
    r = orchestrator_client.post("/api/orchestrator/stop")
    assert r.status_code == 409


def test_orchestrator_two_profiles_run_simultaneously(orchestrator_client):
    """서로 다른 프로필은 동시에 자동매매를 돌릴 수 있어야 한다 — 전략별 수익률 비교 목적."""
    name2 = orchestrator_client.post(
        "/api/profiles",
        json={"label": "모의투자2", "initial_balance": 5000, "strategy": "ict"}).json()["name"]

    r1 = orchestrator_client.post("/api/orchestrator/start", json={"profile": "default", "trade": False})
    assert r1.status_code == 200
    r2 = orchestrator_client.post("/api/orchestrator/start", json={"profile": name2, "trade": False})
    assert r2.status_code == 200

    assert _wait_for(lambda: (_runner_status(orchestrator_client, "default") or {}).get("cycles_done", 0) >= 1)
    assert _wait_for(lambda: (_runner_status(orchestrator_client, name2) or {}).get("cycles_done", 0) >= 1)

    status = orchestrator_client.get("/api/orchestrator/status").json()
    assert len(status["runners"]) == 2

    r = orchestrator_client.post(f"/api/orchestrator/stop?profile={name2}")
    assert r.status_code == 200
    assert _wait_for(lambda: _runner_status(orchestrator_client, name2) is None)
    assert _runner_status(orchestrator_client, "default") is not None
    orchestrator_client.post("/api/orchestrator/stop?profile=default")


def test_config_full_includes_orchestrator_keys(client):
    r = client.get("/api/config/full")
    assert r.status_code == 200
    assert "interval_minutes" in r.json()["orchestrator"]


def test_config_full_put_orchestrator_roundtrip(client):
    original = client.get("/api/config/full").json()["orchestrator"]["interval_minutes"]
    try:
        r = client.put("/api/config/full", json={"orchestrator": {"interval_minutes": 15}})
        assert r.status_code == 200
        assert r.json()["orchestrator"]["interval_minutes"] == 15
    finally:
        client.put("/api/config/full", json={"orchestrator": {"interval_minutes": original}})
