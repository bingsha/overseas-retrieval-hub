"""Scholarly retrieval orchestration with TTL caching and upstream throttling."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from app.adapters.openalex import OpenAlexAdapter
from app.models.scholar import (
    ScholarSearchQuery,
    ScholarSearchResponse,
    ScholarSourceStatus,
)
from app.services.caching import make_cache_key, serve_cached

if TYPE_CHECKING:
    import httpx

    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore


class ScholarService:
    def __init__(
        self,
        openalex: OpenAlexAdapter,
        *,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._openalex = openalex
        self._cache = cache
        self._limiter = limiter

    async def search(
        self,
        query: str,
        *,
        open_access_only: bool,
        limit: int,
    ) -> ScholarSearchResponse:
        namespace = "scholar:openalex"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(
                namespace,
                query=query,
                open_access_only=open_access_only,
                limit=limit,
            ),
            parse=ScholarSearchResponse.model_validate_json,
            fetch=lambda: self._fetch(query, open_access_only=open_access_only, limit=limit),
            source="openalex",
            source_id=f"search:{query}",
            source_url=f"https://api.openalex.org/works?search={quote(query, safe='')}",
        )

    async def _fetch(
        self,
        query: str,
        *,
        open_access_only: bool,
        limit: int,
    ) -> ScholarSearchResponse:
        if self._limiter is not None:
            await self._limiter.acquire("openalex")
        results = await self._openalex.search(
            query,
            open_access_only=open_access_only,
            limit=limit,
        )
        return ScholarSearchResponse(
            query=ScholarSearchQuery(
                provider="openalex",
                query=query,
                open_access_only=open_access_only,
                limit=limit,
            ),
            results=results,
            sources=[ScholarSourceStatus(name="openalex", status="ok")],
            reason=None if results else "no results found",
        )


def build_scholar_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
) -> ScholarService:
    return ScholarService(
        OpenAlexAdapter(
            client,
            base_url=settings.openalex_base_url,
            mailto=settings.openalex_mailto or None,
        ),
        cache=cache,
        limiter=limiter,
    )
