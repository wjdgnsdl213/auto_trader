"""DB 마이그레이션 CLI — 스키마 변경사항을 기존 DB에 안전하게 반영.

Store()가 생성될 때마다(오케스트레이터/대시보드 기동 시) 자동으로 마이그레이션이 실행되지만,
운영 중 수동으로 확인하거나 배포 전에 미리 반영해두고 싶을 때 이 커맨드로 실행한다.
컬럼 추가만 지원한다(기존 데이터 보존) — 컬럼 삭제/타입 변경은 지원하지 않는다.

사용: python -m src.data.migrate
"""
from __future__ import annotations

import logging
import sys

from ..config import db_path
from .store import Store


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    path = db_path()
    print(f"DB: {path}")
    Store(path)  # 생성자에서 _migrate() 자동 실행 (추가된 컬럼은 INFO 로그로 출력됨)
    print("마이그레이션 완료 (스키마 최신 상태)")


if __name__ == "__main__":
    main()
