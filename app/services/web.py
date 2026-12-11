"""General web search orchestration across SearXNG and DeepSeek."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from urllib.parse import quote

from app.adapters.deepseek_search import DeepseekSearchAdapter
from app.adapters.searxng import SearxngAdapter
from app.errors import ApiError, ErrorCode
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

DEEPSEEK_SEARCH_DOC_URL = "https://api-docs.deepseek.com/api/search"


def _web_response_cacheable(response: WebSearchResponse) -> bool:
    """空结果与降级结果不写缓存，避免把上游故障固化进 TTL。"""
    return bool(response.results) and not response.degraded and not response.partial


class WebSearchService:
    def __init__(
        self,
        searxng: SearxngAdapter,
        deepseek: DeepseekSearchAdapter,
        *,
        searxng_base_url: str | None,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._searxng = searxng
        self._deepseek = deepseek
        self._searxng_base_url = searxng_base_url.rstrip("/") if searxng_base_url else None
        self._cache = cache
        self._limiter = limiter

    async def search(
        self,
        provider: WebProvider,
        query: str,
        *,
        language: str | None,
        limit: int,
        question: str | None = None,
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
                question=question,
            ),
            parse=WebSearchResponse.model_validate_json,
            fetch=lambda: self._fetch(
                provider,
                query,
                language=language,
                limit=limit,
                question=question,
            ),
            source=provider,
            source_id=f"query:{query}",
            source_url=self._source_url(provider, query, language=language),
            cacheable=_web_response_cacheable,
        )

    async def _fetch(
        self,
        provider: WebProvider,
        query: str,
        *,
        language: str | None,
        limit: int,
        question: str | None = None,
    ) -> WebSearchResponse:
        if self._limiter is not None:
            await self._limiter.acquire(provider)
        degraded = False
        source_error: str | None = None
        if provider == "searxng":
            page = await self._searxng.search(query, language=language, limit=limit)
            if page.unresponsive_engines and not page.results:
                raise ApiError(
                    503,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "all SearXNG engines are unresponsive",
                )
            degraded = bool(page.unresponsive_engines)
            if degraded:
                source_error = "unresponsive engines: " + "; ".join(page.unresponsive_engines)
            results = page.results
            # searxng 的 language 是显式查询参数，只要传了就生效。
            language_applied: bool | None = True if language else None
        elif provider == "deepseek":
            page = await self._deepseek.search(
                query, language=language, limit=limit, question=question
            )
            results = page.results
            language_applied = page.language_applied
        else:  # 路由已校验；这里保留防御分支，避免静默落到错误来源。
            raise ValueError(f"unsupported web provider: {provider}")
        return WebSearchResponse(
            query=WebSearchQuery(
                provider=provider,
                query=query,
                language=language,
                limit=limit,
                language_applied=language_applied,
                question=question,
            ),
            results=results,
            sources=[WebSourceStatus(name=provider, status="ok", error=source_error)],
            degraded=degraded,
            reason=None if results else "no results found",
        )

    def _source_url(self, provider: WebProvider, query: str, *, language: str | None) -> str:
        if provider == "deepseek":
            # 该接口只接受 POST；缓存条目的 source_url 记官方文档地址，
            # 精确查询由 source_id 保留。
            return DEEPSEEK_SEARCH_DOC_URL
        encoded = quote(query, safe="")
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
        cache=cache,
        limiter=limiter,
    )
