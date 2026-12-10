"""Page fetch orchestration: validation before cache, TTL cache after success."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.adapters.web_fetch import WebFetchAdapter
from app.models.web import FetchResponse
from app.services.caching import make_cache_key, serve_cached
from app.url_guard import validate_fetch_url

if TYPE_CHECKING:
    import httpx

    from app.adapters.amazon_page import RobotsCache
    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore

NAMESPACE = "web:fetch"


class FetchService:
    def __init__(
        self,
        adapter: WebFetchAdapter,
        *,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._adapter = adapter
        self._cache = cache
        self._limiter = limiter

    async def fetch(self, url: str) -> FetchResponse:
        # 先做无 DNS 的语法校验：非法 URL 不读缓存，也不触发任何网络请求。
        normalised = validate_fetch_url(url)
        return await serve_cached(
            self._cache,
            namespace=NAMESPACE,
            cache_key=make_cache_key(NAMESPACE, url=normalised),
            parse=FetchResponse.model_validate_json,
            fetch=lambda: self._fetch(normalised),
            source="http",
            source_id=f"url:{normalised}",
            source_url=normalised,
        )

    async def _fetch(self, url: str) -> FetchResponse:
        if self._limiter is not None:
            await self._limiter.acquire("fetch")
        return await self._adapter.fetch(url)


def build_fetch_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
    robots_cache: RobotsCache | None = None,
) -> FetchService:
    return FetchService(
        WebFetchAdapter(
            client,
            max_bytes=settings.fetch_max_bytes,
            max_text_chars=settings.fetch_max_text_chars,
            min_text_chars=settings.fetch_min_text_chars,
            robots_cache=robots_cache,
        ),
        cache=cache,
        limiter=limiter,
    )
