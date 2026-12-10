"""E-commerce retrieval routes."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    enforce_rate_limit,
    get_ecommerce_listing_service,
    get_ecommerce_service,
    require_query_param,
    require_token,
)
from app.errors import ApiError, ErrorCode
from app.models.ecommerce import EcommerceListingResponse, EcommerceSearchResponse
from app.services.ecommerce import EcommerceService
from app.services.ecommerce_listing import EcommerceListingService

SUPPORTED_PROVIDERS = frozenset({"amazon_page"})
SUPPORTED_MARKETPLACES = frozenset({"amazon_us"})
ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")

router = APIRouter(
    tags=["ecommerce"],
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)

ProviderQuery = Annotated[
    str,
    Query(description="Upstream provider: amazon_page (public page direct fetch)"),
]
MarketplaceQuery = Annotated[str, Query(description="Target marketplace")]
AsinQuery = Annotated[
    str,
    Query(description="Amazon ASIN (10 alphanumeric characters)"),
]
RefreshQuery = Annotated[
    bool,
    Query(description="Bypass the daily cache; upstream fetch is still rate limited"),
]


def _validate_query(provider: str, marketplace: str, asin: str) -> str:
    """Shared validation for search and listing endpoints."""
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
    normalised_asin = require_query_param("asin", asin)
    if ASIN_PATTERN.fullmatch(normalised_asin) is None:
        raise ApiError(
            422,
            ErrorCode.INVALID_REQUEST,
            "invalid request parameter: asin must be 10 alphanumeric characters",
        )
    return normalised_asin


@router.get(
    "/v1/ecommerce/search",
    response_model=EcommerceSearchResponse,
    summary="Fetch a product price snapshot from a marketplace",
)
async def search_ecommerce(
    service: Annotated[EcommerceService, Depends(get_ecommerce_service)],
    provider: ProviderQuery = "amazon_page",
    marketplace: MarketplaceQuery = "amazon_us",
    asin: AsinQuery = "",
    refresh: RefreshQuery = False,
) -> EcommerceSearchResponse:
    normalised_asin = _validate_query(provider, marketplace, asin)
    return await service.search(
        marketplace=marketplace,
        asin=normalised_asin,
        refresh=refresh,
    )


@router.get(
    "/v1/ecommerce/listing",
    response_model=EcommerceListingResponse,
    summary="Fetch a product variant matrix from a listing page",
)
async def listing_ecommerce(
    service: Annotated[EcommerceListingService, Depends(get_ecommerce_listing_service)],
    provider: ProviderQuery = "amazon_page",
    marketplace: MarketplaceQuery = "amazon_us",
    asin: AsinQuery = "",
    refresh: RefreshQuery = False,
) -> EcommerceListingResponse:
    normalised_asin = _validate_query(provider, marketplace, asin)
    return await service.listing(
        marketplace=marketplace,
        asin=normalised_asin,
        refresh=refresh,
    )
