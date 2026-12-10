"""电商服务层测试：当日缓存、refresh 绕过、当日熔断与次日恢复。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest

from app.errors import ApiError, ErrorCode
from app.services.caching import make_cache_key
from app.services.ecommerce import CircuitBreaker, build_ecommerce_service
from app.store.cache import CacheStore
from app.store.schema import init_db

if TYPE_CHECKING:
    from pathlib import Path

ASIN = "B0EXAMPLE1"
PRODUCT_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0EXAMPLE1">'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
    '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"USD"}}'
    "</script>"
    '<span id="productTitle">Example Widget</span>'
    '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
)
NO_PRICE_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0EXAMPLE1">'
    '<span id="productTitle">Example Widget</span>'
)
INTERSTITIAL_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0EXAMPLE1">'
    "<html><body>To continue, please click the Continue shopping button.</body></html>"
)
ROBOTS_OK = "User-agent: *\nDisallow: /gp/cart/\n"
TODAY = date(2026, 12, 7)


class UpstreamScript:
    """按脚本依次返回上游响应，并统计商品页请求次数。"""

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.product_requests = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        if request.url.path.startswith("/dp/"):
            self.product_requests += 1
            return self._responses.pop(0)
        return httpx.Response(404, text="unexpected path")


class SettingsStub:
    amazon_base_url = "https://www.amazon.com"
    fetch_max_bytes = 2_000_000
    http_timeout_seconds = 20.0


def build_service(script: UpstreamScript, *, cache: CacheStore | None = None):
    client = httpx.AsyncClient(transport=httpx.MockTransport(script.handler))
    return build_ecommerce_service(client, SettingsStub(), cache=cache, limiter=None)


def cache_key(asin: str = ASIN) -> str:
    return make_cache_key("ecommerce:amazon_page", marketplace="amazon_us", asin=asin)


@pytest.fixture
def cache(tmp_path: Path) -> CacheStore:
    db_path = tmp_path / "retrieval.db"
    init_db(db_path)
    return CacheStore(db_path)


async def test_first_fetch_not_cached(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script)

    response = await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert response.results[0].page_price == 29.99
    assert response.results[0].cached is False
    assert response.sources[0].name == "amazon_page"
    assert response.sources[0].status == "ok"
    assert response.sources[0].error is None
    assert script.product_requests == 1


async def test_second_query_served_from_daily_cache(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script, cache=cache)

    await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    second = await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert second.results[0].cached is True
    assert second.results[0].stale is False
    assert script.product_requests == 1


async def test_refresh_bypasses_daily_cache(cache: CacheStore) -> None:
    script = UpstreamScript(
        [httpx.Response(200, text=PRODUCT_HTML), httpx.Response(200, text=PRODUCT_HTML)]
    )
    service = build_service(script, cache=cache)

    await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    refreshed = await service.search(marketplace="amazon_us", asin=ASIN, refresh=True, today=TODAY)

    assert refreshed.results[0].cached is False
    assert script.product_requests == 2


async def test_upstream_503_trips_circuit_without_cache(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(503, text="busy")])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    assert exc_info.value.code == ErrorCode.UPSTREAM_UNAVAILABLE

    # 熔断后的请求不再回源，直接 503。
    with pytest.raises(ApiError) as followup_info:
        await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    assert followup_info.value.status_code == 503
    assert script.product_requests == 1


async def test_circuit_serves_expired_cache_as_stale(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script, cache=cache)
    await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    # 把当日缓存改写成已过期（两天前写入）。
    entry = cache.get(cache_key())
    assert entry is not None
    cache.set(
        cache_key(),
        source=entry.source,
        source_id=entry.source_id,
        source_url=entry.source_url,
        payload=entry.payload,
        ttl_seconds=600,
        now=datetime.now(UTC) - timedelta(days=2),
    )

    breaker_service = build_service(UpstreamScript([httpx.Response(503, text="busy")]), cache=cache)
    # refresh 回源失败：回退过期快照并标 stale，同时触发当日熔断。
    served = await breaker_service.search(
        marketplace="amazon_us", asin=ASIN, refresh=True, today=TODAY
    )

    assert served.results[0].cached is True
    assert served.results[0].stale is True
    assert served.degraded is True
    assert served.sources[0].status == "failed"

    # 熔断后普通查询不再回源，继续返回同一份 stale 快照。
    followup = await breaker_service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    assert followup.results[0].stale is True


async def test_circuit_recovers_next_day(cache: CacheStore) -> None:
    script = UpstreamScript(
        [httpx.Response(503, text="busy"), httpx.Response(200, text=PRODUCT_HTML)]
    )
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError):
        await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    next_day = await service.search(
        marketplace="amazon_us", asin=ASIN, today=TODAY + timedelta(days=1)
    )

    assert next_day.results[0].page_price == 29.99
    assert next_day.results[0].cached is False
    assert script.product_requests == 2


async def test_refresh_failure_falls_back_to_cached_snapshot(cache: CacheStore) -> None:
    """refresh 回源失败时回退已有缓存并标 stale，不丢已有数据。"""
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script, cache=cache)
    await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    failing = build_service(UpstreamScript([httpx.Response(503, text="busy")]), cache=cache)
    served = await failing.search(marketplace="amazon_us", asin=ASIN, refresh=True, today=TODAY)

    assert served.results[0].page_price == 29.99
    assert served.results[0].cached is True
    assert served.results[0].stale is True
    assert served.degraded is True


async def test_circuit_serves_fresh_cache_without_stale_flag(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script, cache=cache)
    await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    breaker = CircuitBreaker()
    breaker.trip("amazon_us", ASIN, today=TODAY)
    tripped_service = build_ecommerce_service(
        httpx.AsyncClient(transport=httpx.MockTransport(script.handler)),
        SettingsStub(),
        cache=cache,
        limiter=None,
        breaker=breaker,
    )

    served = await tripped_service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert served.results[0].cached is True
    assert served.results[0].stale is False
    assert served.degraded is False


async def test_access_blocked_trips_circuit_and_is_not_cached(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=INTERSTITIAL_HTML)])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == ErrorCode.ACCESS_BLOCKED
    # 无效页面不落缓存，且当日熔断：第二次请求不再回源。
    assert cache.get(cache_key()) is None
    with pytest.raises(ApiError) as followup_info:
        await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    assert followup_info.value.status_code == 503
    assert script.product_requests == 1


async def test_unknown_availability_snapshot_is_cached(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=NO_PRICE_HTML)])
    service = build_service(script, cache=cache)

    first = await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)
    second = await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert first.results[0].availability == "unknown"
    assert first.results[0].page_price is None
    assert second.results[0].cached is True
    assert script.product_requests == 1


async def test_cached_response_reports_current_refresh_flag(cache: CacheStore) -> None:
    """refresh=true 写入缓存后，普通查询的回显 query 不能仍是 true。"""
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_HTML)])
    service = build_service(script, cache=cache)

    first = await service.search(marketplace="amazon_us", asin=ASIN, refresh=True, today=TODAY)
    second = await service.search(marketplace="amazon_us", asin=ASIN, today=TODAY)

    assert first.query.refresh is True
    assert second.query.refresh is False
    assert second.results[0].cached is True
    assert script.product_requests == 1
