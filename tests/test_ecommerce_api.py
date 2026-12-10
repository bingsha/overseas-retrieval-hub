"""`/v1/ecommerce/search` 接口测试：鉴权、参数校验、成功响应与上游错误映射。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

AUTH = {"Authorization": "Bearer test-token"}
ASIN = "B0EXAMPLE1"
PARAMS = {"marketplace": "amazon_us", "asin": ASIN}

PRODUCT_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="{asin}">'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
    '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"USD"}}'
    "</script>"
    '<span id="productTitle">Example Widget</span>'
    '<span class="a-price a-text-price"><span class="a-offscreen">$39.99</span></span>'
    '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
)
LISTING_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="{asin}">'
    '<span id="productTitle">Example Parent Listing</span>'
    '<script type="application/json" id="twister-data">'
    '{"dataToReturn": {'
    '"dimensions": ["Color", "Size"],'
    '"dimensionValuesDisplayData": {'
    '"B0CHILD001": ["1-black", "S"],'
    '"B0CHILD002": ["1-black", "M"]}}}'
    "</script>"
)
ROBOTS_OK = "User-agent: *\nDisallow: /gp/cart/\n"


def _requested_asin(request: httpx.Request) -> str:
    return request.url.path.rsplit("/", 1)[-1]


def _product_response(request: httpx.Request, template: str = PRODUCT_HTML) -> httpx.Response:
    return httpx.Response(200, text=template.replace("{asin}", _requested_asin(request)))


def make_client(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> TestClient:
    def build(_settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.main.build_http_client", build)
    return TestClient(create_app(settings))


@pytest.fixture
def client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        if request.url.path.startswith("/dp/"):
            return _product_response(request)
        return httpx.Response(404, text="unexpected")

    with make_client(settings, monkeypatch, handler) as test_client:
        yield test_client


def test_search_returns_snapshot(client: TestClient) -> None:
    response = client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == {
        "provider": "amazon_page",
        "marketplace": "amazon_us",
        "asin": ASIN,
        "refresh": False,
    }
    assert body["sources"][0]["name"] == "amazon_page"
    assert body["sources"][0]["status"] == "ok"
    assert body["degraded"] is False
    assert body["partial"] is False
    assert body["reason"] is None

    snapshot = body["results"][0]
    # 第 3 节字段逐一存在；本页可解析的字段有值。
    assert snapshot["marketplace"] == "amazon_us"
    assert snapshot["asin"] == ASIN
    assert snapshot["title"] == "Example Widget"
    assert snapshot["list_price"] == 39.99
    assert snapshot["page_price"] == 29.99
    assert snapshot["currency"] == "USD"
    assert snapshot["package_count"] == 1
    assert snapshot["promo_type"] == "none"
    assert snapshot["estimated_final_price"] is None
    assert snapshot["availability"] == "in_stock"
    assert snapshot["captured_at"]
    assert snapshot["fetched_at"]
    assert snapshot["source"] == "amazon_page"
    assert snapshot["source_url"].endswith(f"/dp/{ASIN}")
    assert snapshot["cached"] is False


def test_search_serves_daily_cache_on_repeat(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    product_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal product_calls
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        if request.url.path.startswith("/dp/"):
            product_calls += 1
            return _product_response(request)
        return httpx.Response(404, text="unexpected")

    with make_client(settings, monkeypatch, handler) as test_client:
        first = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)
        second = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)

    assert first.json()["results"][0]["cached"] is False
    assert second.json()["results"][0]["cached"] is True
    assert product_calls == 1


def test_search_refresh_bypasses_cache(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    product_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal product_calls
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        if request.url.path.startswith("/dp/"):
            product_calls += 1
            return _product_response(request)
        return httpx.Response(404, text="unexpected")

    with make_client(settings, monkeypatch, handler) as test_client:
        test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)
        refreshed = test_client.get(
            "/v1/ecommerce/search", params={**PARAMS, "refresh": "true"}, headers=AUTH
        )

    assert refreshed.json()["results"][0]["cached"] is False
    assert product_calls == 2


def test_search_requires_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, text=PRODUCT_HTML.replace("{asin}", ASIN)),
    ) as test_client:
        response = test_client.get("/v1/ecommerce/search", params=PARAMS)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_search_requires_asin(client: TestClient) -> None:
    response = client.get("/v1/ecommerce/search", params={"marketplace": "amazon_us"}, headers=AUTH)

    assert response.status_code == 422
    assert "asin" in response.json()["error"]["message"]


@pytest.mark.parametrize("bad_asin", ["b0example1", "B0EXAMPLE", "B0-EXAMPLE1"])
def test_search_rejects_invalid_asin(client: TestClient, bad_asin: str) -> None:
    response = client.get("/v1/ecommerce/search", params={"asin": bad_asin}, headers=AUTH)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_search_rejects_unknown_provider(client: TestClient) -> None:
    response = client.get(
        "/v1/ecommerce/search",
        params={**PARAMS, "provider": "keepa"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_search_rejects_unknown_marketplace(client: TestClient) -> None:
    response = client.get(
        "/v1/ecommerce/search",
        params={**PARAMS, "marketplace": "amazon_uk"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_search_maps_upstream_503(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        return httpx.Response(503, text="busy")

    with make_client(settings, monkeypatch, handler) as test_client:
        response = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_search_maps_robots_blocked(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /dp/\n")
        return httpx.Response(200, text=PRODUCT_HTML.replace("{asin}", ASIN))

    with make_client(settings, monkeypatch, handler) as test_client:
        response = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "robots_blocked"


def test_circuit_breaker_survives_across_requests(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """熔断必须跨请求生效：deps 每请求新建 service，但 breaker 在 app.state。"""
    product_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal product_calls
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        product_calls += 1
        return httpx.Response(503, text="busy")

    with make_client(settings, monkeypatch, handler) as test_client:
        first = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)
        second = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)

    assert first.status_code == 503
    assert second.status_code == 503
    # 熔断后第二个请求不再回源。
    assert product_calls == 1


def test_robots_fetched_once_across_requests(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """robots.txt 缓存进程级：两个不同 ASIN 的请求只抓一次 robots。"""
    robots_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal robots_calls
        if request.url.path == "/robots.txt":
            robots_calls += 1
            return httpx.Response(200, text=ROBOTS_OK)
        return _product_response(request)

    with make_client(settings, monkeypatch, handler) as test_client:
        first = test_client.get("/v1/ecommerce/search", params=PARAMS, headers=AUTH)
        second = test_client.get(
            "/v1/ecommerce/search", params={**PARAMS, "asin": "B0EXAMPLE2"}, headers=AUTH
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert robots_calls == 1


def test_listing_returns_variant_matrix(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent_asin = "B0PARENT01"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        return _product_response(request, LISTING_HTML)

    with make_client(settings, monkeypatch, handler) as test_client:
        response = test_client.get(
            "/v1/ecommerce/listing",
            params={"marketplace": "amazon_us", "asin": parent_asin},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["query"]["asin"] == parent_asin
    matrix = body["results"][0]
    assert matrix["dimensions"] == ["Color", "Size"]
    assert matrix["variant_count"] == 2
    assert matrix["variants"][0]["values"] == {"Color": "1-black", "Size": "S"}
    assert "page_price" not in response.text


def test_listing_requires_valid_asin(client: TestClient) -> None:
    response = client.get("/v1/ecommerce/listing", params={"asin": "bad"}, headers=AUTH)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
