"""Health check response models."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
    time: datetime


class ReadinessChecks(BaseModel):
    database: Literal["ok", "error"]
    cache: Literal["enabled", "disabled"]


class ReadinessResponse(BaseModel):
    status: Literal["ok", "error"]
    version: str
    time: datetime
    checks: ReadinessChecks
