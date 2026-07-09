"""모의투자 버전(프로필) 레지스트리 — 프로필마다 독립된 SQLite DB 파일을 매핑한다.

레지스트리 자체는 data/profiles.json에 저장되고, 각 프로필의 실제 잔고/주문/분석은
프로필별 SQLite 파일(Store)에 저장된다. default 프로필은 기존 data/trading.db에
매핑해 하위 호환을 유지한다.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Callable

from .store import Store

DEFAULT_PROFILE = "default"
DEFAULT_DB_FILE = "trading.db"


class ProfileRegistry:
    def __init__(self, data_dir: Path, default_initial_balance: Callable[[], float]):
        self.data_dir = data_dir
        self.path = data_dir / "profiles.json"
        self._default_initial_balance = default_initial_balance
        self._data = self._load()

    def _load(self) -> dict:
        if self.path.exists():
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        # 최초 실행: 기존 data/trading.db를 default 프로필로 등록
        data = {
            "active": DEFAULT_PROFILE,
            "profiles": {
                DEFAULT_PROFILE: {
                    "label": "모의투자1",
                    "db": DEFAULT_DB_FILE,
                    "initial_balance": float(self._default_initial_balance()),
                    "strategy": "default",
                    "created_at": int(time.time()),
                }
            },
        }
        self._write(data)
        return data

    def _write(self, data: dict | None = None):
        data = self._data if data is None else data
        self.data_dir.mkdir(exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def list(self) -> list[dict]:
        active = self._data["active"]
        return [{"name": name, "active": name == active, "strategy": meta.get("strategy", "default"), **meta}
                for name, meta in self._data["profiles"].items()]

    def active(self) -> str:
        return self._data["active"]

    def strategy_for(self, name: str) -> str:
        if name not in self._data["profiles"]:
            raise KeyError(f"알 수 없는 프로필: {name}")
        return self._data["profiles"][name].get("strategy", "default")

    def set_strategy(self, name: str, strategy: str):
        if name not in self._data["profiles"]:
            raise KeyError(f"알 수 없는 프로필: {name}")
        self._data["profiles"][name]["strategy"] = strategy
        self._write()

    def active_db_path(self) -> Path:
        return self.db_path_for(self._data["active"])

    def db_path_for(self, name: str) -> Path:
        if name not in self._data["profiles"]:
            raise KeyError(f"알 수 없는 프로필: {name}")
        return self.data_dir / self._data["profiles"][name]["db"]

    def set_active(self, name: str):
        if name not in self._data["profiles"]:
            raise KeyError(f"알 수 없는 프로필: {name}")
        self._data["active"] = name
        self._write()

    def create(self, label: str, initial_balance: float, strategy: str = "default") -> str:
        name = uuid.uuid4().hex[:8]
        db_file = f"profile_{name}.db"
        self._data["profiles"][name] = {
            "label": label,
            "db": db_file,
            "initial_balance": float(initial_balance),
            "strategy": strategy,
            "created_at": int(time.time()),
        }
        self._write()
        # DB 파일 생성 + 생성 시점 잔고 시딩 (이후 초기자본을 바꿔도 이미 만든 프로필엔 영향 없음)
        # 커넥션을 명시적으로 닫아야 한다 — Windows는 열린 핸들이 남아있으면 이후 delete()의
        # 파일 삭제가 PermissionError로 실패한다.
        seed_store = Store(self.data_dir / db_file)
        seed_store.kv_set("balance", str(float(initial_balance)))
        seed_store.conn.close()
        return name

    def delete(self, name: str):
        if name not in self._data["profiles"]:
            raise KeyError(f"알 수 없는 프로필: {name}")
        if name == self._data["active"]:
            raise ValueError("활성 프로필은 삭제할 수 없습니다 (다른 프로필로 전환 후 삭제)")
        if len(self._data["profiles"]) <= 1:
            raise ValueError("마지막 남은 프로필은 삭제할 수 없습니다")
        db_file = self._data["profiles"][name]["db"]
        del self._data["profiles"][name]
        self._write()
        db_path = self.data_dir / db_file
        try:
            if db_path.exists():
                db_path.unlink()
        except OSError:
            # 파일이 잠겨 있어도(OneDrive 동기화, 뒤늦게 닫히는 SQLite 핸들 등) 레지스트리에서는
            # 이미 지워졌으니 성공으로 취급 — 고아 DB 파일만 남고 사용자에게는 더 보이지 않는다.
            pass
