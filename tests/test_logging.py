from __future__ import annotations

import json
import logging

from app.logging_config import JsonFormatter, request_id_var, setup_logging


def test_setup_logging_sets_root_level() -> None:
    root = logging.getLogger()
    original = root.level
    try:
        setup_logging("WARNING")
        assert root.level == logging.WARNING
    finally:
        root.setLevel(original)


def _record(message: str = "message", level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("app.test", level, __file__, 1, message, None, None)


def test_formatter_emits_json_with_request_id() -> None:
    token = request_id_var.set("req-1")
    try:
        payload = json.loads(JsonFormatter().format(_record()))
    finally:
        request_id_var.reset(token)

    assert payload["request_id"] == "req-1"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["message"] == "message"
    assert payload["timestamp"]


def test_formatter_includes_access_fields() -> None:
    record = _record("request completed")
    record.method = "GET"
    record.path = "/healthz"
    record.status_code = 200
    record.duration_ms = 1.25

    payload = json.loads(JsonFormatter().format(record))

    assert payload["method"] == "GET"
    assert payload["path"] == "/healthz"
    assert payload["status_code"] == 200
    assert payload["duration_ms"] == 1.25


def test_setup_logging_is_idempotent() -> None:
    setup_logging("ERROR")
    setup_logging("ERROR")

    handlers = [h for h in logging.getLogger().handlers if getattr(h, "retrieval_json", False)]

    assert len(handlers) == 1


def test_setup_logging_silences_httpx_request_urls() -> None:
    """httpx 的 INFO 日志会打印完整请求 URL，可能含查询串凭据。"""
    httpx_logger = logging.getLogger("httpx")
    original = httpx_logger.level
    try:
        setup_logging("INFO")
        assert httpx_logger.level == logging.WARNING
    finally:
        httpx_logger.setLevel(original)


def test_formatter_includes_diagnostic_fields_but_not_ip() -> None:
    record = _record("egress probe completed")
    record.country = "US"
    record.asin = "B0EXAMPLE1"
    record.ip = "203.0.113.10"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["country"] == "US"
    assert payload["asin"] == "B0EXAMPLE1"
    assert "ip" not in payload
