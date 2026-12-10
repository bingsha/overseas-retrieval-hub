"""E-commerce orchestration: daily cache, per-ASIN circuit breaker, throttling."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.adapters.amazon_page import AmazonPageAdapter, RobotsCache
from app.errors import ApiError, ErrorCode
from app.models.ecommerce import (
    EcommerceSearchQuery,
    EcommerceSearchResponse,
    EcommerceSourceStatus,
)
from app.services.caching import TRANSIENT_ERROR_CODES, make_cache_key, serve_cached
from app.store.cache import ttl_seconds_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx

    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore

logger = logging.getLogger("app.ecommerce")

NAMESPACE = "ecommerce:amazon_page"


@dataclass
class CircuitBreaker:
    """当日熔断：按 (marketplace, asin) 记录触发日期，次日自动恢复。"""

    tripped: dict[tuple[str, str], date] = field(default_factory=dict)

    def trip(self, marketplace: str, asin: str, *, today: date) -> None:
        self.tripped[(marketplace, asin)] = today

    def is_tripped(self, marketplace: str, asin: str, *, today: date) -> bool:
        return self.tripped.get((marketplace, asin)) == today


class EcommerceService:
    def __init__(
        self,
        adapter: AmazonPageAdapter,
        *,
        base_url: str,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._adapter = adapter
        self._base_url = base_url.rstrip("/")
        self._cache = cache
        self._limiter = limiter
        self._breaker = breaker or CircuitBreaker()

    async def search(
        self,
        *,
        marketplace: str,
        asin: str,
        refresh: bool = False,
        today: date | None = None,
    ) -> EcommerceSearchResponse:
        day = today or datetime.now(UTC).date()
        if self._breaker.is_tripped(marketplace, asin, today=day):
            response = await self._serve_tripped(marketplace, asin)
            response.query.refresh = refresh
            return response
        if refresh:
            response = await self._fetch_and_cache(marketplace, asin, refresh=refresh, today=day)
            response.query.refresh = refresh
            return response
        response = await serve_cached(
            self._cache,
            namespace=NAMESPACE,
            cache_key=self._cache_key(marketplace, asin),
            parse=EcommerceSearchResponse.model_validate_json,
            fetch=self._fetch_response(marketplace, asin, today=day),
            source="amazon_page",
            source_id=f"asin:{asin}",
            source_url=self._source_url(asin),
        )
        # 缓存 payload 可能由 refresh=true 写入；回显必须反映本次请求。
        response.query.refresh = refresh
        return response

    def _cache_key(self, marketplace: str, asin: str) -> str:
        return make_cache_key(NAMESPACE, marketplace=marketplace, asin=asin)

    def _source_url(self, asin: str) -> str:
        return f"{self._base_url}/dp/{asin}"

    def _fetch_response(
        self,
        marketplace: str,
        asin: str,
        *,
        today: date,
        refresh: bool = False,
    ) -> Callable[[], Awaitable[EcommerceSearchResponse]]:
        async def fetch() -> EcommerceSearchResponse:
            if self._limiter is not None:
                await self._limiter.acquire("amazon_page")
            try:
                snapshot = await self._adapter.fetch(marketplace=marketplace, asin=asin)
            except ApiError as exc:
                if exc.status_code == 503 and exc.code in {
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    ErrorCode.ACCESS_BLOCKED,
                }:
                    logger.warning("circuit tripped for %s/%s", marketplace, asin)
                    self._breaker.trip(marketplace, asin, today=today)
                raise
            return EcommerceSearchResponse(
                query=EcommerceSearchQuery(marketplace=marketplace, asin=asin, refresh=refresh),
                results=[snapshot],
                sources=[{"name": "amazon_page", "status": "ok"}],
                reason=None,
            )

        return fetch

    async def _fetch_and_cache(
        self, marketplace: str, asin: str, *, refresh: bool, today: date
    ) -> EcommerceSearchResponse:
        try:
            response = await self._fetch_response(marketplace, asin, today=today, refresh=refresh)()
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
                    source_url=self._source_url(asin),
                    payload=response.model_dump_json(),
                    ttl_seconds=ttl_seconds_for(NAMESPACE),
                )
            except sqlite3.Error:
                logger.warning("cache write failed", exc_info=True)
        return response.mark_cached(cached=False)

    async def _cached_response(
        self, marketplace: str, asin: str, *, stale: bool
    ) -> EcommerceSearchResponse | None:
        """Read a cached snapshot, optionally flagged as stale; None if unusable."""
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
            parsed = EcommerceSearchResponse.model_validate_json(entry.payload)
        except ValidationError:
            return None
        return parsed.mark_cached(cached=True, stale=stale)

    async def _serve_tripped(self, marketplace: str, asin: str) -> EcommerceSearchResponse:
        """熔断期间：优先回放缓存（过期标 stale），无缓存则 503。"""
        if self._cache is not None:
            try:
                entry = await asyncio.to_thread(self._cache.get, self._cache_key(marketplace, asin))
            except sqlite3.Error:
                logger.warning("cache read failed", exc_info=True)
                entry = None
            if entry is not None:
                try:
                    parsed = EcommerceSearchResponse.model_validate_json(entry.payload)
                except ValidationError:
                    parsed = None
                if parsed is not None:
                    if entry.is_expired():
                        parsed = parsed.mark_cached(cached=True, stale=True)
                        parsed.degraded = True
                        parsed.sources = [
                            EcommerceSourceStatus(
                                name="amazon_page",
                                status="failed",
                                error="circuit open; stale cache served",
                            )
                        ]
                    else:
                        parsed.mark_cached(cached=True)
                    return parsed
        raise ApiError(
            503,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"circuit open for {marketplace}/{asin} today and no cached snapshot",
        )


def build_ecommerce_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
    breaker: CircuitBreaker | None = None,
    robots_cache: RobotsCache | None = None,
) -> EcommerceService:
    return EcommerceService(
        AmazonPageAdapter(
            client,
            base_url=settings.amazon_base_url,
            max_bytes=settings.fetch_max_bytes,
            timeout_seconds=settings.http_timeout_seconds,
            robots_cache=robots_cache,
        ),
        base_url=settings.amazon_base_url,
        cache=cache,
        limiter=limiter,
        breaker=breaker,
    )
