"""로그 파일 저장 + 로테이션 설정 검증."""
import logging

import pytest

import src.logging_setup as ls


@pytest.fixture
def clean_root_logger():
    root = logging.getLogger()
    original = root.handlers[:]
    yield root
    for h in root.handlers[:]:
        root.removeHandler(h)
        h.close()
    for h in original:
        root.addHandler(h)


def test_setup_logging_creates_rotating_file_handler(tmp_path, monkeypatch, clean_root_logger):
    monkeypatch.setattr(ls, "ROOT", tmp_path)
    ls.setup_logging("testlogger")

    logger = logging.getLogger("testlogger")
    logger.info("hello world")

    log_file = tmp_path / "logs" / "testlogger.log"
    assert log_file.exists()
    assert "hello world" in log_file.read_text(encoding="utf-8")

    from logging.handlers import TimedRotatingFileHandler
    assert any(isinstance(h, TimedRotatingFileHandler) for h in clean_root_logger.handlers)
