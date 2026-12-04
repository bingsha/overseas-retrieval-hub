"""Liveness and authenticated health checks."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from app import __version__
from app.api.deps import enforce_rate_limit, require_token
from app.models.health import HealthResponse

router = APIRouter(tags=["health"])


def _health() -> HealthResponse:
    return HealthResponse(version=__version__, time=datetime.now(UTC))


@router.get("/healthz", response_model=HealthResponse, summary="Liveness probe")
async def healthz() -> HealthResponse:
    """Public probe for containers and load balancers."""
    return _health()


@router.get(
    "/v1/health",
    response_model=HealthResponse,
    summary="Authenticated health check",
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)
async def health() -> HealthResponse:
    return _health()
