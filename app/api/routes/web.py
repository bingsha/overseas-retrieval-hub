"""General web discovery and controlled page fetch routes."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    enforce_rate_limit,
    get_fetch_service,
    get_web_search_service,
    require_query_param,
    require_token,
)
from app.errors import ApiError, ErrorCode
from app.models.web import FetchResponse, WebSearchResponse
from app.services.fetch import FetchService
from app.services.web import WebSearchService, as_web_provider

SUPPORTED_PROVIDERS = frozenset({"auto", "searxng", "deepseek"})
LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")

router = APIRouter(
    tags=["web"],
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)


@router.get(
    "/v1/web/search",
    response_model=WebSearchResponse,
    summary="Discover web pages",
)
async def search_web(
    service: Annotated[WebSearchService, Depends(get_web_search_service)],
    provider: Annotated[
        str,
        Query(
            description=(
                "Upstream provider: auto (searxng preferred, deepseek fallback), "
                "searxng or deepseek"
            )
        ),
    ] = "searxng",
    query: Annotated[
        str | None,
        Query(min_length=1, max_length=128, description="Free-text web search query"),
    ] = None,
    language: Annotated[
        str | None,
        Query(min_length=2, max_length=10, description="Preferred language, e.g. en or zh-CN"),
    ] = None,
    question: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=128,
            description="Original user question (deepseek only, forwarded as ori_question)",
        ),
    ] = None,
    limit: Annotated[
        int,
        Query(ge=1, le=50, description="Maximum number of results to return"),
    ] = 10,
) -> WebSearchResponse:
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}; expected one of {supported}",
        )
    if question is not None and not question.strip():
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "invalid request parameter: question")
    if provider == "searxng" and question is not None:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "question is only supported with provider=deepseek",
        )
    query = require_query_param("query", query)
    return await service.search(
        as_web_provider(provider),
        query,
        language=_normalise_language(language),
        limit=limit,
        question=question,
    )


@router.get(
    "/v1/fetch",
    response_model=FetchResponse,
    summary="Fetch and clean one web page",
)
async def fetch_page(
    service: Annotated[FetchService, Depends(get_fetch_service)],
    url: Annotated[
        str,
        Query(
            min_length=8,
            max_length=8192,
            description="Absolute http(s) URL to fetch",
        ),
    ],
) -> FetchResponse:
    return await service.fetch(url)


def _normalise_language(value: str | None) -> str | None:
    if value is None:
        return None
    normalised = value.strip().lower()
    if not normalised:
        return None
    if not LANGUAGE_PATTERN.fullmatch(normalised):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "invalid request parameter: language",
        )
    return normalised
