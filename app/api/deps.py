"""Shared route dependencies."""

from __future__ import annotations

import hashlib
import math
import secrets
from typing import Annotated

from fastapi import Header, Request

from app.config import Settings
from app.errors import ApiError, ErrorCode
from app.rate_limit import CallerRateLimiter, UpstreamLimiter
from app.services.ecommerce import EcommerceService, build_ecommerce_service
from app.services.ecommerce_listing import (
    EcommerceListingService,
    build_ecommerce_listing_service,
)
from app.services.egress import EgressService
from app.services.fetch import FetchService, build_fetch_service
from app.services.oss import OssService, build_oss_service
from app.services.scholar import ScholarService, build_scholar_service
from app.services.web import WebSearchService, build_web_search_service
from app.store.cache import CacheStore


def get_settings(request: Request) -> Settings:
    """Return the settings bound to the running application."""
    return request.app.state.settings


def get_cache_store(request: Request) -> CacheStore | None:
    return request.app.state.cache_store


def get_upstream_limiter(request: Request) -> UpstreamLimiter:
    return request.app.state.upstream_limiter


def get_oss_service(request: Request) -> OssService:
    return build_oss_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
    )


def get_scholar_service(request: Request) -> ScholarService:
    return build_scholar_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
    )


def get_ecommerce_service(request: Request) -> EcommerceService:
    return build_ecommerce_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
        breaker=request.app.state.ecommerce_breaker,
        robots_cache=request.app.state.robots_cache,
    )


def get_ecommerce_listing_service(request: Request) -> EcommerceListingService:
    return build_ecommerce_listing_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
        robots_cache=request.app.state.robots_cache,
    )


def get_web_search_service(request: Request) -> WebSearchService:
    return build_web_search_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
    )


def get_egress_service(request: Request) -> EgressService:
    settings = get_settings(request)
    return EgressService(
        request.app.state.http_client,
        url=settings.egress_url,
        cache=request.app.state.egress_cache,
    )


def get_fetch_service(request: Request) -> FetchService:
    return build_fetch_service(
        request.app.state.http_client,
        get_settings(request),
        cache=get_cache_store(request),
        limiter=get_upstream_limiter(request),
        robots_cache=request.app.state.robots_cache,
    )


def require_query_param(name: str, value: str | None) -> str:
    """Return a trimmed required query value or raise the unified 422 error."""
    normalised = value.strip() if isinstance(value, str) else ""
    if not normalised:
        raise ApiError(
            422,
            ErrorCode.INVALID_REQUEST,
            f"invalid request parameter: {name}",
        )
    return normalised


async def enforce_rate_limit(request: Request) -> None:
    """Reject callers that exceed their per-minute budget."""
    limiter: CallerRateLimiter = request.app.state.caller_limiter
    caller_id = getattr(request.state, "caller_id", "anonymous")
    retry_after = limiter.check(caller_id)
    if retry_after is None:
        return
    raise ApiError(
        429,
        ErrorCode.RATE_LIMITED,
        "caller rate limit exceeded",
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


async def require_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Require a bearer token that matches ``RETRIEVAL_API_TOKEN``.

    An unset server token fails closed instead of accepting any credential.
    """
    expected = get_settings(request).api_token.get_secret_value()
    if not expected:
        raise ApiError(
            503,
            ErrorCode.SERVER_MISCONFIGURED,
            "RETRIEVAL_API_TOKEN is not configured on the server",
        )

    scheme, _, token = (authorization or "").partition(" ")
    # 字节比对：非 ASCII 头值在 compare_digest(str, str) 下会抛 TypeError，
    # 从而把 401 变成 500。
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise ApiError(
            401,
            ErrorCode.UNAUTHORIZED,
            "missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # 只保留指纹用于限流分桶，避免在进程状态里保存令牌原文。
    request.state.caller_id = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
