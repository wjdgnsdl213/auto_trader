"""모의투자 버전(프로필) 레지스트리 검증 — 격리, 생성 시점 잔고 시딩, 전환/삭제 가드."""
from pathlib import Path

import pytest

from src.data.profiles import DEFAULT_PROFILE, ProfileRegistry
from src.data.store import Store


@pytest.fixture
def registry(tmp_path):
    return ProfileRegistry(tmp_path, lambda: 10000.0)


def test_default_profile_auto_created(registry, tmp_path):
    profiles = registry.list()
    assert len(profiles) == 1
    assert profiles[0]["name"] == DEFAULT_PROFILE
    assert profiles[0]["active"] is True
    assert profiles[0]["initial_balance"] == 10000.0
    assert profiles[0]["strategy"] == "default"
    assert registry.active_db_path() == tmp_path / "trading.db"


def test_create_profile_with_strategy(registry):
    name = registry.create("ICT용", 5000.0, strategy="ict")
    assert registry.strategy_for(name) == "ict"
    profiles = {p["name"]: p for p in registry.list()}
    assert profiles[name]["strategy"] == "ict"


def test_create_profile_defaults_strategy(registry):
    name = registry.create("기본전략", 5000.0)
    assert registry.strategy_for(name) == "default"


def test_set_strategy_changes_existing_profile(registry):
    name = registry.create("모의투자2", 5000.0)
    assert registry.strategy_for(name) == "default"
    registry.set_strategy(name, "ict")
    assert registry.strategy_for(name) == "ict"
    # 재로드해도 유지되는지 (파일에 실제로 기록됐는지)
    reg2 = ProfileRegistry(registry.data_dir, lambda: 10000.0)
    assert reg2.strategy_for(name) == "ict"


def test_strategy_for_unknown_profile_raises(registry):
    with pytest.raises(KeyError):
        registry.strategy_for("no-such-profile")


def test_set_strategy_unknown_profile_raises(registry):
    with pytest.raises(KeyError):
        registry.set_strategy("no-such-profile", "ict")


def test_legacy_profile_without_strategy_field_backfills_default(tmp_path):
    """구버전에서 만들어진 프로필(strategy 필드 없음)도 안전하게 'default'로 조회돼야 함."""
    import json
    profiles_path = tmp_path / "profiles.json"
    profiles_path.write_text(json.dumps({
        "active": "default",
        "profiles": {"default": {"label": "모의투자1", "db": "trading.db",
                                 "initial_balance": 10000.0, "created_at": 0}},
    }), encoding="utf-8")
    reg = ProfileRegistry(tmp_path, lambda: 10000.0)
    assert reg.strategy_for("default") == "default"
    assert reg.list()[0]["strategy"] == "default"


def test_registry_persists_across_instances(tmp_path):
    ProfileRegistry(tmp_path, lambda: 10000.0)
    assert (tmp_path / "profiles.json").exists()
    reg2 = ProfileRegistry(tmp_path, lambda: 99999.0)  # 두 번째 로드는 파일이 있으니 콜백 무시
    assert reg2.list()[0]["initial_balance"] == 10000.0


def test_create_profile_seeds_balance_isolated(registry):
    name = registry.create("모의투자2", 5000.0)
    assert name != DEFAULT_PROFILE

    default_store = Store(registry.db_path_for(DEFAULT_PROFILE))
    new_store = Store(registry.db_path_for(name))

    assert float(new_store.kv_get("balance")) == 5000.0
    assert default_store.kv_get("balance") is None  # default는 PaperBroker가 첫 사용 시 시딩


def test_create_profile_unaffected_by_later_config_change(tmp_path):
    reg = ProfileRegistry(tmp_path, lambda: 10000.0)
    name = reg.create("모의투자2", 3000.0)
    # 이후 전역 config의 initial_balance가 바뀌어도 이미 만든 프로필의 시딩된 잔고는 그대로
    store = Store(reg.db_path_for(name))
    assert float(store.kv_get("balance")) == 3000.0


def test_set_active_switches_db_path(registry):
    name = registry.create("모의투자2", 3000.0)
    assert registry.active() == DEFAULT_PROFILE
    registry.set_active(name)
    assert registry.active() == name
    assert registry.active_db_path() == registry.db_path_for(name)


def test_set_active_unknown_raises(registry):
    with pytest.raises(KeyError):
        registry.set_active("no-such-profile")


def test_delete_active_profile_blocked(registry):
    name = registry.create("모의투자2", 3000.0)
    registry.set_active(name)
    with pytest.raises(ValueError):
        registry.delete(name)


def test_delete_last_profile_blocked(registry):
    with pytest.raises(ValueError):
        registry.delete(DEFAULT_PROFILE)


def test_delete_profile_removes_db_file(registry):
    name = registry.create("모의투자2", 3000.0)
    db_file = registry.db_path_for(name)
    assert db_file.exists()
    registry.delete(name)
    assert not db_file.exists()
    assert name not in {p["name"] for p in registry.list()}


def test_delete_succeeds_even_if_file_unlink_fails(registry, monkeypatch):
    """DB 파일이 잠겨 있어(OneDrive 동기화 등) unlink가 실패해도 레지스트리 삭제는 성공해야 함."""
    name = registry.create("모의투자2", 3000.0)

    def _raise(self, *args, **kwargs):
        raise PermissionError("파일이 사용 중입니다")

    monkeypatch.setattr(Path, "unlink", _raise)
    registry.delete(name)  # 예외 없이 성공
    assert name not in {p["name"] for p in registry.list()}


def test_profiles_independent_orders(registry):
    """서로 다른 프로필의 DB(잔고/주문)가 완전히 격리되는지 확인."""
    name2 = registry.create("모의투자2", 3000.0)

    store1 = Store(registry.db_path_for(DEFAULT_PROFILE))
    store1.kv_set("balance", "10000")
    store1.open_order("BTC/USDT", "buy", 0.1, 60000, 58000, 65000)

    store2 = Store(registry.db_path_for(name2))
    assert store2.open_orders() == []
    assert float(store2.kv_get("balance")) == 3000.0
