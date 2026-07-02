"""Tests for core/logger.py."""
import json
import logging
from pathlib import Path

from core.logger import get_logger, log_with_context


def _fresh_name(base: str) -> str:
    """Return a unique logger name to avoid handler-reuse across tests."""
    import uuid
    return f"{base}_{uuid.uuid4().hex[:8]}"


def test_log_file_created(tmp_path: Path) -> None:
    name = _fresh_name("create")
    get_logger(name, log_dir=tmp_path)
    assert (tmp_path / f"{name}.log").exists()


def test_log_record_is_valid_json(tmp_path: Path) -> None:
    name = _fresh_name("json")
    logger = get_logger(name, log_dir=tmp_path)
    logger.info("hello world")
    lines = (tmp_path / f"{name}.log").read_text().strip().splitlines()
    assert lines
    doc = json.loads(lines[-1])
    assert doc["msg"] == "hello world"
    assert doc["level"] == "INFO"
    assert "ts" in doc
    assert doc["agent"] == name


def test_log_with_context_fields(tmp_path: Path) -> None:
    name = _fresh_name("ctx")
    logger = get_logger(name, log_dir=tmp_path)
    log_with_context(logger, logging.INFO, "api call", endpoint="/products", status=200)
    lines = (tmp_path / f"{name}.log").read_text().strip().splitlines()
    doc = json.loads(lines[-1])
    assert doc["ctx"]["endpoint"] == "/products"
    assert doc["ctx"]["status"] == 200


def test_get_logger_idempotent(tmp_path: Path) -> None:
    name = _fresh_name("idem")
    l1 = get_logger(name, log_dir=tmp_path)
    l2 = get_logger(name, log_dir=tmp_path)
    assert l1 is l2
    assert len(l1.handlers) == 2  # file + stderr; not doubled


def test_multiple_records_appended(tmp_path: Path) -> None:
    name = _fresh_name("multi")
    logger = get_logger(name, log_dir=tmp_path)
    logger.info("first")
    logger.info("second")
    lines = (tmp_path / f"{name}.log").read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["msg"] == "first"
    assert json.loads(lines[1])["msg"] == "second"


def test_log_dir_created_if_missing(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "nested"
    name = _fresh_name("nested")
    get_logger(name, log_dir=nested)
    assert nested.exists()
    assert (nested / f"{name}.log").exists()
