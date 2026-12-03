"""Unified error envelope."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.errors import ErrorCode


class ErrorDetail(BaseModel):
    code: ErrorCode
    message: str
    request_id: str | None = None
    upstream_status: int | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorDetail = Field(description="Machine-readable failure detail")
