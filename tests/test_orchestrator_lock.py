"""오케스트레이터 중복 실행 방지 락 검증."""
import os

import src.orchestrator as orch_mod
from src.orchestrator import PidLock


def test_acquire_succeeds_when_no_lock_file(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_mod, "db_path", lambda: tmp_path / "trading.db")
    lock = PidLock("orchestrator")
    assert lock.acquire() is True
    assert lock.path.read_text() == str(os.getpid())
    lock.release()
    assert not lock.path.exists()


def test_acquire_fails_when_alive_pid_holds_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_mod, "db_path", lambda: tmp_path / "trading.db")
    lock1 = PidLock("orchestrator")
    assert lock1.acquire() is True  # 자기 자신의 PID로 락 파일 생성(현재 프로세스는 살아있음)

    lock2 = PidLock("orchestrator")
    assert lock2.acquire() is False  # 같은(살아있는) PID가 이미 락 보유 중


def test_acquire_succeeds_when_stale_pid(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_mod, "db_path", lambda: tmp_path / "trading.db")
    lock = PidLock("orchestrator")
    lock.path.write_text("999999999")  # 존재하지 않을 법한 PID
    assert lock.acquire() is True  # 죽은 PID면 락을 새로 가져올 수 있어야 함


def test_different_names_dont_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_mod, "db_path", lambda: tmp_path / "trading.db")
    main_lock = PidLock("orchestrator")
    watch_lock = PidLock("orchestrator_watch")
    assert main_lock.acquire() is True
    assert watch_lock.acquire() is True  # 서로 다른 모드는 독립적으로 실행 가능
