"""대시보드 Basic Auth — DASHBOARD_USER/PASS 설정 시에만 활성화되는지 검증."""
import base64

from fastapi.testclient import TestClient

import src.server.app as appmod
from tests.test_server import FakeExchange


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "exchange", FakeExchange())
    monkeypatch.setattr(appmod, "db_path", lambda: tmp_path / "test.db")
    monkeypatch.setattr(appmod, "save_config", lambda cfg: None)
    return TestClient(appmod.app)


def _basic(user: str, pw: str) -> dict:
    token = base64.b64encode(f"{user}:{pw}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_passthrough_when_not_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_USER", raising=False)
    monkeypatch.delenv("DASHBOARD_PASS", raising=False)
    client = _client(tmp_path, monkeypatch)
    assert client.get("/api/config").status_code == 200


def test_rejects_without_credentials_when_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "alice")
    monkeypatch.setenv("DASHBOARD_PASS", "s3cret")
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/config")
    assert r.status_code == 401
    assert "WWW-Authenticate" in r.headers


def test_rejects_wrong_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "alice")
    monkeypatch.setenv("DASHBOARD_PASS", "s3cret")
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/config", headers=_basic("alice", "wrong"))
    assert r.status_code == 401


def test_accepts_correct_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "alice")
    monkeypatch.setenv("DASHBOARD_PASS", "s3cret")
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/config", headers=_basic("alice", "s3cret"))
    assert r.status_code == 200
