"""General web search orchestration across SearXNG and DeepSeek."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from urllib.parse import quote

from app.adapters.deepseek_search import DeepseekSearchAdapter
from app.adapters.searxng import SearxngAdapter
from app.models.web import (
    WebProvider,
    WebSearchQuery,
    WebSearchResponse,
    WebSourceStatus,
)
from app.services.caching import make_cache_key, serve_cached

if TYPE_CHECKING:
    import httpx

    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore


class WebSearchService:
    def __init__(
        self,
        searxng: SearxngAdapter,
        deepseek: DeepseekSearchAdapter,
        *,
        searxng_base_url: str | None,
        deepseek_base_url: str,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._searxng = searxng
        self._deepseek = deepseek
        self._searxng_base_url = searxng_base_url.rstrip("/") if searxng_base_url else None
        self._deepseek_base_url = deepseek_base_url.rstrip("/")
        self._cache = cache
        self._limiter = limiter

    async def search(
        self,
        provider: WebProvider,
        query: str,
        *,
        language: str | None,
        limit: int,
    ) -> WebSearchResponse:
        namespace = f"web:{provider}"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(
                namespace,
                query=query,
                language=language,
                limit=limit,
            ),
            parse=WebSearchResponse.model_validate_json,
            fetch=lambda: self._fetch(
                provider,
                query,
                language=language,
                limit=limit,
            ),
            source=provider,
            source_id=f"query:{query}",
            source_url=self._source_url(provider, query, language=language),
        )

    async def _fetch(
        self,
        provider: WebProvider,
        query: str,
        *,
        language: str | None,
        limit: int,
    ) -> WebSearchResponse:
        if self._limiter is not None:
            await self._limiter.acquire(provider)
        if provider == "searxng":
            results = await self._searxng.search(query, language=language, limit=limit)
        elif provider == "deepseek":
            results = await self._deepseek.search(query, language=language, limit=limit)
        else:  # 路由已校验；这里保留防御分支，避免静默落到错误来源。
            raise ValueError(f"unsupported web provider: {provider}")
        return WebSearchResponse(
            query=WebSearchQuery(
                provider=provider,
                query=query,
                language=language,
                limit=limit,
            ),
            results=results,
            sources=[WebSourceStatus(name=provider, status="ok")],
            reason=None if results else "no results found",
        )

    def _source_url(self, provider: WebProvider, query: str, *, language: str | None) -> str:
        encoded = quote(query, safe="")
        if provider == "deepseek":
            return f"{self._deepseek_base_url}/v1/tools/search?query={encoded}"
        base = self._searxng_base_url or "searxng"
        language_param = f"&language={quote(language, safe='')}" if language else ""
        return f"{base}/search?q={encoded}{language_param}"


def as_web_provider(value: str) -> WebProvider:
    """Narrow a validated route parameter to the provider literal."""
    return cast(WebProvider, value)


def build_web_search_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
) -> WebSearchService:
    return WebSearchService(
        SearxngAdapter(client, base_url=settings.searxng_base_url),
        DeepseekSearchAdapter(
            client,
            base_url=settings.deepseek_base_url,
            api_key=settings.deepseek_api_key.get_secret_value(),
        ),
        searxng_base_url=settings.searxng_base_url,
        deepseek_base_url=settings.deepseek_base_url,
        cache=cache,
        limiter=limiter,
    )
