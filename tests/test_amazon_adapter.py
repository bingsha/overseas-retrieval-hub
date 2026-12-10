"""Amazon 公开页适配器测试：robots 判定、单次抓取不重试、错误映射。

一律不联网：robots.txt 与商品页都走 ``httpx.MockTransport``。
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import pytest

from app.adapters.amazon_page import AmazonPageAdapter, RobotsCache
from app.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
PRODUCT_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="B0EXAMPLE1">'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
    '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"USD"}}'
    "</script>"
    '<span id="productTitle">Example Widget</span>'
    '<span class="a-price a-text-price"><span class="a-offscreen">$39.99</span></span>'
    '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
)
ROBOTS_ALLOWED = "User-agent: *\nDisallow: /gp/cart/\n"


def _html_for(asin: str) -> str:
    return PRODUCT_HTML.replace("B0EXAMPLE1", asin)


def _adapter(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    max_bytes: int = 2_000_000,
    timeout_seconds: float = 20.0,
) -> tuple[AmazonPageAdapter, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def counting_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(counting_handler))
    adapter = AmazonPageAdapter(
        client,
        base_url="https://www.amazon.com",
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
    )
    return adapter, requests


async def test_fetch_returns_snapshot() -> None:
    adapter, requests = _adapter(lambda request: httpx.Response(200, text=PRODUCT_HTML))

    snapshot = await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert snapshot.asin == "B0EXAMPLE1"
    assert snapshot.source == "amazon_page"
    assert snapshot.source_url == "https://www.amazon.com/dp/B0EXAMPLE1"
    assert snapshot.title == "Example Widget"
    assert snapshot.page_price == 29.99
    assert snapshot.list_price == 39.99
    assert snapshot.currency == "USD"
    assert snapshot.availability == "in_stock"
    assert snapshot.captured_at == snapshot.fetched_at
    # 只访问商品页路径，robots 未缓存时先取一次 robots.txt。
    paths = [request.url.path for request in requests]
    assert "/dp/B0EXAMPLE1" in paths


async def test_fetch_reuses_cached_robots() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        return httpx.Response(200, text=_html_for(request.url.path.rsplit("/", 1)[-1]))

    adapter, _ = _adapter(handler)
    await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")
    await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE2")

    assert calls.count("/robots.txt") == 1


async def test_fetch_maps_missing_fields() -> None:
    html = (
        '<input type="hidden" id="ASIN" value="B0EXAMPLE1">'
        '<span id="productTitle">Example Widget</span>'
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    snapshot = await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert snapshot.page_price is None
    assert snapshot.field_status["page_price"] == "missing"
    assert snapshot.availability == "unknown"


async def test_fetch_503_raises_without_retry() -> None:
    adapter, requests = _adapter(lambda _request: httpx.Response(503, text="busy"))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "upstream_unavailable"
    assert exc_info.value.upstream_status == 503
    # 熔断场景不计入重试：商品页只收到 1 次请求（robots.txt 是独立请求）。
    product_requests = [r for r in requests if r.url.path == "/dp/B0EXAMPLE1"]
    assert len(product_requests) == 1


async def test_fetch_captcha_page_raises_access_blocked() -> None:
    captcha_html = (
        "<html><body>To discuss automated access to Amazon data please contact "
        "api-services-support@amazon.com</body></html>"
    )
    adapter, requests = _adapter(lambda _request: httpx.Response(200, text=captcha_html))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "access_blocked"
    assert len([r for r in requests if r.url.path == "/dp/B0EXAMPLE1"]) == 1


async def test_fetch_continue_shopping_interstitial_raises_access_blocked() -> None:
    interstitial = (
        "<html><body>To continue, please click the Continue shopping button below.</body></html>"
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=interstitial))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "access_blocked"


async def test_fetch_validate_captcha_path_raises_access_blocked() -> None:
    page = '<html><body><a href="/errors_page/validateCaptcha">continue</a></body></html>'
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=page))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.code == "access_blocked"


async def test_fetch_page_without_product_title_raises_access_blocked() -> None:
    adapter, _ = _adapter(
        lambda _request: httpx.Response(200, text="<html><body>page</body></html>")
    )

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "access_blocked"


async def test_fetch_asin_mismatch_raises_parse_failed() -> None:
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=_html_for("B0OTHER001")))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"


async def test_fetch_missing_asin_signals_raises_parse_failed() -> None:
    html = PRODUCT_HTML.replace(
        '<input type="hidden" id="ASIN" name="ASIN" value="B0EXAMPLE1">', ""
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.code == "parse_failed"


async def test_fetch_accepts_canonical_asin_signal() -> None:
    html = (
        '<link rel="canonical" href="https://www.amazon.com/Example/dp/B0EXAMPLE1">'
        '<span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    snapshot = await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert snapshot.page_price == 29.99


async def test_fetch_cny_price_raises_parse_failed() -> None:
    html = (
        '<input type="hidden" id="ASIN" value="B0EXAMPLE1">'
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
        '"offers":{"@type":"Offer","price":"66.59","priceCurrency":"CNY"}}'
        "</script>"
        '<span id="productTitle">Example Widget</span>'
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"


async def test_fetch_price_without_currency_raises_parse_failed() -> None:
    html = (
        '<input type="hidden" id="ASIN" value="B0EXAMPLE1">'
        '<span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">29.99</span></span>'
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.code == "parse_failed"


async def test_fetch_conflicting_currency_signals_raises_parse_failed() -> None:
    html = (
        '<input type="hidden" id="ASIN" value="B0EXAMPLE1">'
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
        '"offers":{"@type":"Offer","priceCurrency":"USD"}}'
        "</script>"
        '<span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">¥66.59</span></span>'
    )
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=html))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"


async def test_fetch_rejects_response_over_byte_limit() -> None:
    oversized = PRODUCT_HTML + ("x" * 5000)
    adapter, _ = _adapter(
        lambda _request: httpx.Response(200, text=oversized),
        max_bytes=1024,
    )

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"


async def test_fetch_decoding_error_maps_parse_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        return httpx.Response(
            200,
            content=b"not-gzip",
            headers={"content-encoding": "gzip"},
        )

    adapter, _ = _adapter(handler)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "parse_failed"


async def test_fetch_invalid_base_url_maps_server_misconfigured() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, text=PRODUCT_HTML))
    )
    adapter = AmazonPageAdapter(client, base_url="http://[::1")

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "server_misconfigured"


async def test_fetch_404_maps_not_found() -> None:
    adapter, _ = _adapter(lambda _request: httpx.Response(404, text="gone"))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "not_found"


async def test_fetch_robots_disallow_skips_page() -> None:
    robots_disallow = "User-agent: *\nDisallow: /dp/\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots_disallow)
        return httpx.Response(200, text=PRODUCT_HTML)

    adapter, requests = _adapter(handler)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "robots_blocked"
    assert all(request.url.path != "/dp/B0EXAMPLE1" for request in requests)


async def test_fetch_robots_failure_fails_open_with_warning() -> None:
    adapter, requests = _adapter(
        lambda request: (
            httpx.Response(500, text="error")
            if request.url.path == "/robots.txt"
            else httpx.Response(200, text=PRODUCT_HTML)
        )
    )

    snapshot = await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert snapshot.page_price == 29.99
    assert any(request.url.path == "/dp/B0EXAMPLE1" for request in requests)


async def test_fetch_other_upstream_status_maps_502() -> None:
    adapter, _ = _adapter(lambda _request: httpx.Response(418, text="teapot"))

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 502


async def test_robots_cache_shared_between_adapters() -> None:
    """进程级 robots 缓存：不同 adapter 实例共享同一次 robots.txt 抓取。"""
    robots_cache = RobotsCache()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        return httpx.Response(200, text=_html_for(request.url.path.rsplit("/", 1)[-1]))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    first = AmazonPageAdapter(client, base_url="https://www.amazon.com", robots_cache=robots_cache)
    second = AmazonPageAdapter(client, base_url="https://www.amazon.com", robots_cache=robots_cache)

    await first.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")
    await second.fetch(marketplace="amazon_us", asin="B0EXAMPLE2")

    assert calls.count("/robots.txt") == 1


async def test_fetch_429_retries_then_maps_rate_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.adapters.amazon_page._backoff", _no_backoff)
    product_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal product_calls
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        product_calls += 1
        return httpx.Response(429, text="slow down")

    adapter, _ = _adapter(handler)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.code == "upstream_rate_limited"
    assert exc_info.value.upstream_status == 429
    # 429 可重试：共 3 次请求（首次 + 2 次重试）。
    assert product_calls == 3


async def test_fetch_429_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.adapters.amazon_page._backoff", _no_backoff)
    responses = [httpx.Response(429, text="slow down"), httpx.Response(200, text=PRODUCT_HTML)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        return responses.pop(0)

    adapter, _ = _adapter(handler)

    snapshot = await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert snapshot.page_price == 29.99


async def test_fetch_timeout_maps_504(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.adapters.amazon_page._backoff", _no_backoff)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    adapter, _ = _adapter(handler)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 504
    # 超时可重试：首次 + 2 次重试。
    assert attempts == 3


async def test_fetch_stops_retrying_when_time_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 0.0}
    monkeypatch.setattr("app.adapters.amazon_page._monotonic", lambda: clock["now"])

    async def _slow_backoff(_attempt: int) -> None:
        clock["now"] += 30

    monkeypatch.setattr("app.adapters.amazon_page._backoff", _slow_backoff)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    adapter, _ = _adapter(handler, timeout_seconds=20.0)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 504
    assert exc_info.value.code == "upstream_unavailable"
    # 第一次超时后预算已耗尽，不再发起第二次请求。
    assert attempts == 1


class _ClockAdvancingStream(httpx.AsyncByteStream):
    """按块推进假时钟，用于验证慢速滴流不会突破总预算。"""

    def __init__(self, clock: dict[str, float], *, chunks: int = 3, step: float = 10.0) -> None:
        self._clock = clock
        self._chunks = chunks
        self._step = step

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(self._chunks):
            self._clock["now"] += self._step
            yield b"x"


async def test_fetch_slow_body_cannot_exceed_total_time_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 0.0}
    monkeypatch.setattr("app.adapters.amazon_page._monotonic", lambda: clock["now"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_ALLOWED)
        return httpx.Response(200, stream=_ClockAdvancingStream(clock))

    adapter, _ = _adapter(handler, timeout_seconds=20.0)

    with pytest.raises(ApiError) as exc_info:
        await adapter.fetch(marketplace="amazon_us", asin="B0EXAMPLE1")

    assert exc_info.value.status_code == 504
    assert exc_info.value.code == "upstream_unavailable"


class _SlowResponse:
    """最小响应替身：首个字节到达前阻塞，用于命中 wait_for 超时分支。"""

    charset_encoding = "utf-8"

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        await asyncio.sleep(0.5)
        yield b"x"


async def test_read_limited_maps_wait_for_timeout_to_504() -> None:
    adapter, _ = _adapter(lambda _request: httpx.Response(200, text=PRODUCT_HTML))

    with pytest.raises(ApiError) as exc_info:
        await adapter._read_limited(_SlowResponse(), deadline=time.monotonic() + 0.05)

    assert exc_info.value.status_code == 504
    assert exc_info.value.code == "upstream_unavailable"
