"""config.yaml + .env 로더."""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def load_config(path: str | Path | None = None) -> dict:
    load_dotenv(ROOT / ".env")
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    # .env가 있으면 거래소 설정을 덮어쓴다
    if os.getenv("EXCHANGE"):
        cfg["exchange"] = os.getenv("EXCHANGE")
    return cfg


def save_config(cfg: dict, path: str | Path | None = None):
    """대시보드 설정 UI에서 변경한 값을 config.yaml에 반영.

    주의: yaml.safe_dump로 다시 쓰기 때문에 기존 파일의 주석은 보존되지 않는다.
    """
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)


def data_dir() -> Path:
    d = ROOT / "data"
    d.mkdir(exist_ok=True)
    return d


def profile_registry():
    """모의투자 버전(프로필) 레지스트리. 매번 새로 만들어 profiles.json을 최신으로 읽는다."""
    from .data.profiles import ProfileRegistry
    return ProfileRegistry(data_dir(), lambda: load_config()["paper"]["initial_balance"])


def db_path() -> Path:
    """현재 활성 프로필의 DB 경로."""
    return profile_registry().active_db_path()


def db_path_for(name: str) -> Path:
    return profile_registry().db_path_for(name)
