"""Application error contract shared by routes, services and adapters."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable error codes exposed to API callers."""

    UNAUTHORIZED = "unauthorized"
    SERVER_MISCONFIGURED = "server_misconfigured"
    NOT_FOUND = "not_found"
    INVALID_REQUEST = "invalid_request"
    RATE_LIMITED = "rate_limited"
    UPSTREAM_RATE_LIMITED = "upstream_rate_limited"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    ROBOTS_BLOCKED = "robots_blocked"
    ACCESS_BLOCKED = "access_blocked"
    UNSUPPORTED_CONTENT = "unsupported_content_type"
    PARSE_FAILED = "parse_failed"
    CACHE_ERROR = "cache_error"
    ENDPOINT_RETIRED = "endpoint_retired"


class ApiError(Exception):
    """Raised anywhere in the stack to produce a unified error response."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        *,
        upstream_status: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.upstream_status = upstream_status
        self.headers = headers
