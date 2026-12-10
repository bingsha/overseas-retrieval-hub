"""JSON structured logging with request correlation."""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, ClassVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

ACCESS_FIELDS = ("method", "path", "status_code", "duration_ms")
# 显式白名单：只输出已知安全、非敏感的 extra 字段；不输出 ip、token 等。
DIAGNOSTIC_FIELDS = (
    "country",
    "asin",
    "source",
    "host",
    "page_asins",
    "currency",
    "currency_status",
    "error",
    "captured",
    "failed",
    "changes",
    "purged",
    "alert_failures",
)


class JsonFormatter(logging.Formatter):
    """Render each log record as one JSON object on a single line."""

    _extra_fields: ClassVar[tuple[str, ...]] = (*ACCESS_FIELDS, *DIAGNOSTIC_FIELDS)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id

        for field in self._extra_fields:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str) -> None:
    """Install the JSON handler once and apply the configured level."""
    root = logging.getLogger()
    if not any(getattr(handler, "retrieval_json", False) for handler in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        handler.retrieval_json = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level.upper())
    # httpx 在 INFO 打印完整请求 URL（含查询串）；可能包含部署期凭据，
    # 统一压到 WARNING，上游错误仍由适配器记录。
    logging.getLogger("httpx").setLevel(logging.WARNING)
