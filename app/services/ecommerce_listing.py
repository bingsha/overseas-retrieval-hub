"""Listing variant matrix orchestration: daily cache, robots, failure semantics."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.adapters.amazon_listing_parse import parse_listing_page
from app.adapters.amazon_page import AmazonPageAdapter
from app.errors import ApiError
from app.models.ecommerce import (
    EcommerceListingQuery,
    EcommerceListingResponse,
    EcommerceSourceStatus,
)
from app.services.caching import TRANSIENT_ERROR_CODES, make_cache_key, serve_cached
from app.store.cache import ttl_seconds_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx

    from app.adapters.amazon_page import RobotsCache
    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore

logger = logging.getLogger("app.ecommerce_listing")

NAMESPACE = "ecommerce:amazon_listing"


class EcommerceListingService:
    """Build a variant matrix from one public listing page; never returns prices."""

    def __init__(
        self,
        adapter: AmazonPageAdapter,
        *,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._adapter = adapter
        self._cache = cache
        self._limiter = limiter

    async def listing(
        self,
        *,
        marketplace: str,
        asin: str,
        refresh: bool = False,
    ) -> EcommerceListingResponse:
        if refresh:
            response = await self._fetch_and_cache(marketplace, asin, refresh=refresh)
            response.query.refresh = refresh
            return response
        response = await serve_cached(
            self._cache,
            namespace=NAMESPACE,
            cache_key=self._cache_key(marketplace, asin),
            parse=EcommerceListingResponse.model_validate_json,
            fetch=self._fetch_response(marketplace, asin, refresh=refresh),
            source="amazon_page",
            source_id=f"asin:{asin}",
            source_url=self._adapter.product_url(asin),
        )
        # 缓存 payload 可能由 refresh=true 写入；回显必须反映本次请求。
        response.query.refresh = refresh
        return response

    def _cache_key(self, marketplace: str, asin: str) -> str:
        return make_cache_key(NAMESPACE, marketplace=marketplace, asin=asin)

    def _fetch_response(
        self,
        marketplace: str,
        asin: str,
        *,
        refresh: bool,
    ) -> Callable[[], Awaitable[EcommerceListingResponse]]:
        async def fetch() -> EcommerceListingResponse:
            if self._limiter is not None:
                await self._limiter.acquire("amazon_page")
            html = await self._adapter.fetch_page_html(marketplace=marketplace, asin=asin)
            matrix = parse_listing_page(
                html,
                source_url=self._adapter.product_url(asin),
                fetched_at=datetime.now(UTC),
            )
            return EcommerceListingResponse(
                query=EcommerceListingQuery(marketplace=marketplace, asin=asin, refresh=refresh),
                results=[matrix],
                sources=[EcommerceSourceStatus(name="amazon_page", status="ok")],
                reason=None,
            )

        return fetch

    async def _fetch_and_cache(
        self, marketplace: str, asin: str, *, refresh: bool
    ) -> EcommerceListingResponse:
        try:
            response = await self._fetch_response(marketplace, asin, refresh=refresh)()
        except ApiError as exc:
            if exc.code in TRANSIENT_ERROR_CODES:
                stale = await self._cached_response(marketplace, asin, stale=True)
                if stale is not None:
                    stale.degraded = True
                    stale.sources = [
                        EcommerceSourceStatus(
                            name="amazon_page",
                            status="failed",
                            error="refresh failed; stale cache served",
                        )
                    ]
                    return stale
            raise
        if self._cache is not None:
            try:
                await asyncio.to_thread(
                    self._cache.set,
                    self._cache_key(marketplace, asin),
                    source="amazon_page",
                    source_id=f"asin:{asin}",
                    source_url=self._adapter.product_url(asin),
                    payload=response.model_dump_json(),
                    ttl_seconds=ttl_seconds_for(NAMESPACE),
                )
            except sqlite3.Error:
                logger.warning("cache write failed", exc_info=True)
        return response.mark_cached(cached=False)

    async def _cached_response(
        self, marketplace: str, asin: str, *, stale: bool
    ) -> EcommerceListingResponse | None:
        if self._cache is None:
            return None
        try:
            entry = await asyncio.to_thread(self._cache.get, self._cache_key(marketplace, asin))
        except sqlite3.Error:
            logger.warning("cache read failed", exc_info=True)
            return None
        if entry is None:
            return None
        try:
            parsed = EcommerceListingResponse.model_validate_json(entry.payload)
        except ValidationError:
            return None
        return parsed.mark_cached(cached=True, stale=stale)


def build_ecommerce_listing_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
    robots_cache: RobotsCache | None = None,
) -> EcommerceListingService:
    return EcommerceListingService(
        AmazonPageAdapter(
            client,
            base_url=settings.amazon_base_url,
            max_bytes=settings.fetch_max_bytes,
            timeout_seconds=settings.http_timeout_seconds,
            robots_cache=robots_cache,
        ),
        cache=cache,
        limiter=limiter,
    )
