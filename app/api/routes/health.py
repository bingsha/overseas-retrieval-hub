"""Liveness and authenticated health checks."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app import __version__
from app.api.deps import enforce_rate_limit, get_egress_service, require_token
from app.models.health import EgressResponse, HealthResponse, ReadinessChecks, ReadinessResponse
from app.services.egress import EgressService

if TYPE_CHECKING:
    from pathlib import Path

router = APIRouter(tags=["health"])


def _health() -> HealthResponse:
    return HealthResponse(version=__version__, time=datetime.now(UTC))


@router.get("/healthz", response_model=HealthResponse, summary="Liveness probe")
async def healthz() -> HealthResponse:
    """Public probe for containers and load balancers."""
    return _health()


@router.get("/readyz", response_model=ReadinessResponse, summary="Readiness probe")
async def readyz(request: Request) -> ReadinessResponse | JSONResponse:
    """Public probe that also checks the SQLite file is readable."""
    settings = request.app.state.settings
    database_ok = _database_readable(settings.sqlite_path)
    readiness = ReadinessResponse(
        status="ok" if database_ok else "error",
        version=__version__,
        time=datetime.now(UTC),
        checks=ReadinessChecks(
            database="ok" if database_ok else "error",
            cache="enabled" if settings.cache_enabled else "disabled",
        ),
    )
    if database_ok:
        return readiness
    return JSONResponse(status_code=503, content=readiness.model_dump(mode="json"))


def _database_readable(db_path: Path) -> bool:
    """Open the SQLite file read-only so a missing or locked DB fails readiness."""
    try:
        connection = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
        try:
            connection.execute("SELECT 1").fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error, ValueError):
        return False
    return True


@router.get(
    "/v1/health",
    response_model=HealthResponse,
    summary="Authenticated health check",
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)
async def health() -> HealthResponse:
    return _health()


@router.get(
    "/v1/egress",
    response_model=EgressResponse,
    summary="Report the gateway egress IP and country",
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)
async def egress(
    service: Annotated[EgressService, Depends(get_egress_service)],
) -> EgressResponse:
    """部署后确认出口地区；固定上游、进程内短缓存，不写 SQLite。"""
    return await service.check()
