"""Shared helpers for web search adapters (pure functions)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.errors import ApiError, ErrorCode


def parse_datetime(value: object) -> datetime | None:
    """Parse RFC 3339-ish timestamps defensively; unparseable values become None."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    normalised = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
    try:
        parsed = datetime.fromisoformat(normalised)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def optional_str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def optional_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    return float(value) if isinstance(value, int | float) else None


def optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def require_str(raw: dict[str, object], field: str, *, source: str) -> str:
    value = optional_str(raw.get(field))
    if value is None:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            f"{source} response missing field: {field}",
        )
    return value


def require_list(payload: object, *, source: str) -> list[object]:
    if not isinstance(payload, dict):
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            f"{source} returned an unexpected JSON shape",
        )
    results = payload.get("results")
    if not isinstance(results, list):
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            f"{source} response missing field: results",
        )
    return results


def require_http_url(value: str, *, field: str, source: str) -> str:
    if not value.lower().startswith(("http://", "https://")):
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            f"{source} response has non-http(s) {field}",
        )
    return value
