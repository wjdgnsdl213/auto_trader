"""공용 로깅 설정 — 콘솔 + 자정 로테이션 파일 로그 (logs/<name>.log, 14일 보관)."""
from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler

from .config import ROOT

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(name: str, level: int = logging.INFO):
    logs_dir = ROOT / "logs"
    logs_dir.mkdir(exist_ok=True)
    fmt = logging.Formatter(_FORMAT)

    file_handler = TimedRotatingFileHandler(
        logs_dir / f"{name}.log", when="midnight", backupCount=14, encoding="utf-8")
    file_handler.setFormatter(fmt)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console_handler)
