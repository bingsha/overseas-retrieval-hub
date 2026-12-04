"""Scholarly retrieval routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    enforce_rate_limit,
    get_scholar_service,
    require_query_param,
    require_token,
)
from app.errors import ApiError, ErrorCode
from app.models.scholar import ScholarSearchResponse
from app.services.scholar import ScholarService

SUPPORTED_PROVIDERS = frozenset({"openalex"})

router = APIRouter(
    tags=["scholar"],
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)


@router.get(
    "/v1/scholar/search",
    response_model=ScholarSearchResponse,
    summary="Search scholarly works",
)
async def search_scholar(
    service: Annotated[ScholarService, Depends(get_scholar_service)],
    provider: Annotated[str, Query(description="Upstream provider: openalex")] = "openalex",
    query: Annotated[
        str | None,
        Query(min_length=2, max_length=300, description="Free-text scholarly search query"),
    ] = None,
    open_access_only: Annotated[
        bool,
        Query(description="Restrict results to open-access works"),
    ] = False,
    limit: Annotated[
        int,
        Query(ge=1, le=50, description="Maximum number of works to return"),
    ] = 10,
) -> ScholarSearchResponse:
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}; expected one of {supported}",
        )
    query = require_query_param("query", query)
    return await service.search(
        query,
        open_access_only=open_access_only,
        limit=limit,
    )
