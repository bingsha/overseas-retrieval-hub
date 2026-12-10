"""Listing 变体矩阵测试：契约、失败语义、robots 与当日缓存。

M4-a 只按页面内嵌 ``dimensions`` / ``dimensionValuesDisplayData`` 出矩阵，
无数据必须 parse_failed，禁止用笛卡尔积生成不存在的变体。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest

from app.errors import ApiError
from app.services.caching import make_cache_key
from app.services.ecommerce_listing import build_ecommerce_listing_service
from app.store.cache import CacheStore
from app.store.schema import init_db

if TYPE_CHECKING:
    from pathlib import Path

PARENT_ASIN = "B0PARENT01"
TODAY = date(2026, 12, 7)
ROBOTS_OK = "User-agent: *\nDisallow: /gp/cart/\n"
LISTING_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0PARENT01">'
    '<span id="productTitle">Example Parent Listing</span>'
    '<script type="application/json" id="twister-data">'
    '{"dataToReturn": {'
    '"dimensions": ["Color", "Size"],'
    '"dimensionValuesDisplayData": {'
    '"B0CHILD001": ["1-black", "S"],'
    '"B0CHILD002": ["1-black", "M"],'
    '"B0CHILD003": ["2-white", "S"]}}}'
    "</script>"
)
PRODUCT_ONLY_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0PARENT01">'
    '<span id="productTitle">Example Parent Listing</span>'
)


class UpstreamScript:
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
    return build_ecommerce_listing_service(client, SettingsStub(), cache=cache, limiter=None)


def cache_key(asin: str = PARENT_ASIN) -> str:
    return make_cache_key("ecommerce:amazon_listing", marketplace="amazon_us", asin=asin)


@pytest.fixture
def cache(tmp_path: Path) -> CacheStore:
    db_path = tmp_path / "retrieval.db"
    init_db(db_path)
    return CacheStore(db_path)


async def test_listing_returns_variant_matrix(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=LISTING_HTML)])
    service = build_service(script, cache=cache)

    response = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    matrix = response.results[0]
    assert matrix.dimensions == ["Color", "Size"]
    assert matrix.variant_count == 3
    assert [variant.asin for variant in matrix.variants] == [
        "B0CHILD001",
        "B0CHILD002",
        "B0CHILD003",
    ]
    assert matrix.variants[0].values == {"Color": "1-black", "Size": "S"}
    assert matrix.source_url.endswith(f"/dp/{PARENT_ASIN}")
    assert response.sources[0].status == "ok"
    # 契约要求：listing 响应不含价格字段。
    payload = response.model_dump_json()
    assert "page_price" not in payload
    assert "list_price" not in payload
    assert "estimated_final_price" not in payload


async def test_listing_without_matrix_raises_parse_failed(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=PRODUCT_ONLY_HTML)])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"
    # 失败不落缓存。
    assert cache.get(cache_key()) is None


async def test_listing_rejects_mismatched_dimension_mapping(cache: CacheStore) -> None:
    broken = LISTING_HTML.replace('"B0CHILD002": ["1-black", "M"]', '"B0CHILD002": ["1-black"]')
    script = UpstreamScript([httpx.Response(200, text=broken)])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert exc_info.value.code == "parse_failed"


async def test_listing_robots_disallow_skips_fetch(cache: CacheStore) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /dp/\n")
        return httpx.Response(200, text=LISTING_HTML)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = build_ecommerce_listing_service(client, SettingsStub(), cache=cache, limiter=None)

    with pytest.raises(ApiError) as exc_info:
        await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert exc_info.value.code == "robots_blocked"


async def test_listing_second_query_served_from_daily_cache(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=LISTING_HTML)])
    service = build_service(script, cache=cache)

    first = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)
    second = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert first.results[0].cached is False
    assert second.results[0].cached is True
    assert script.product_requests == 1


async def test_listing_refresh_bypasses_daily_cache(cache: CacheStore) -> None:
    script = UpstreamScript(
        [httpx.Response(200, text=LISTING_HTML), httpx.Response(200, text=LISTING_HTML)]
    )
    service = build_service(script, cache=cache)

    await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)
    refreshed = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN, refresh=True)

    assert refreshed.results[0].cached is False
    assert script.product_requests == 2


async def test_listing_cached_response_reports_current_refresh_flag(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=LISTING_HTML)])
    service = build_service(script, cache=cache)

    first = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN, refresh=True)
    second = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert first.query.refresh is True
    assert second.query.refresh is False
    assert second.results[0].cached is True
    assert script.product_requests == 1


async def test_listing_requires_dimensions_and_mapping_in_same_script(
    cache: CacheStore,
) -> None:
    page = (
        '<input type="hidden" id="ASIN" value="B0PARENT01">'
        '<span id="productTitle">Example Parent Listing</span>'
        '<script type="application/json">{"dimensions": ["Color", "Size"]}</script>'
        '<script type="application/json">'
        '{"dimensionValuesDisplayData": {"B0CHILD001": ["1-black", "S"]}}'
        "</script>"
    )
    script = UpstreamScript([httpx.Response(200, text=page)])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert exc_info.value.code == "parse_failed"


async def test_listing_ignores_unrelated_dimensions_field(cache: CacheStore) -> None:
    page = '<script>{"dimensions": "12 x 8 x 4 in"}</script>' + LISTING_HTML
    script = UpstreamScript([httpx.Response(200, text=page)])
    service = build_service(script, cache=cache)

    response = await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert response.results[0].dimensions == ["Color", "Size"]


async def test_listing_refresh_failure_falls_back_to_stale_cache(cache: CacheStore) -> None:
    script = UpstreamScript([httpx.Response(200, text=LISTING_HTML)])
    service = build_service(script, cache=cache)
    await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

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

    failing = build_service(UpstreamScript([httpx.Response(503, text="busy")]), cache=cache)
    served = await failing.listing(marketplace="amazon_us", asin=PARENT_ASIN, refresh=True)

    assert served.results[0].cached is True
    assert served.results[0].stale is True
    assert served.degraded is True
    assert served.sources[0].status == "failed"


async def test_listing_rejects_invalid_variant_asin(cache: CacheStore) -> None:
    broken = LISTING_HTML.replace('"B0CHILD002"', '"NOT-AN-ASIN"')
    script = UpstreamScript([httpx.Response(200, text=broken)])
    service = build_service(script, cache=cache)

    with pytest.raises(ApiError) as exc_info:
        await service.listing(marketplace="amazon_us", asin=PARENT_ASIN)

    assert exc_info.value.code == "parse_failed"
