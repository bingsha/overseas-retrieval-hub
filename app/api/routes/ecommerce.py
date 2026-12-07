"""E-commerce retrieval routes."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    enforce_rate_limit,
    get_ecommerce_service,
    require_query_param,
    require_token,
)
from app.errors import ApiError, ErrorCode
from app.models.ecommerce import EcommerceSearchResponse
from app.services.ecommerce import EcommerceService

SUPPORTED_PROVIDERS = frozenset({"amazon_page"})
SUPPORTED_MARKETPLACES = frozenset({"amazon_us"})
ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")

router = APIRouter(
    tags=["ecommerce"],
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)


@router.get(
    "/v1/ecommerce/search",
    response_model=EcommerceSearchResponse,
    summary="Fetch a product price snapshot from a marketplace",
)
async def search_ecommerce(
    service: Annotated[EcommerceService, Depends(get_ecommerce_service)],
    provider: Annotated[
        str,
        Query(description="Upstream provider: amazon_page (public page direct fetch)"),
    ] = "amazon_page",
    marketplace: Annotated[str, Query(description="Target marketplace")] = "amazon_us",
    asin: Annotated[
        str,
        Query(description="Amazon ASIN (10 alphanumeric characters)"),
    ] = "",
    refresh: Annotated[
        bool,
        Query(description="Bypass the daily cache; upstream fetch is still rate limited"),
    ] = False,
) -> EcommerceSearchResponse:
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}; expected one of {supported}",
        )
    if marketplace not in SUPPORTED_MARKETPLACES:
        supported = ", ".join(sorted(SUPPORTED_MARKETPLACES))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported marketplace: {marketplace}; expected one of {supported}",
        )
    asin = require_query_param("asin", asin)
    if ASIN_PATTERN.fullmatch(asin) is None:
        raise ApiError(
            422,
            ErrorCode.INVALID_REQUEST,
            "invalid request parameter: asin must be 10 alphanumeric characters",
        )
    return await service.search(marketplace=marketplace, asin=asin, refresh=refresh)
