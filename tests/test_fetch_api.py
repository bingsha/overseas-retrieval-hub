"""`/v1/fetch` 接口测试：SSRF 拒绝、重定向、正文质量、错误分型与缓存。"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

AUTH = {"Authorization": "Bearer test-token"}
FETCH_URL = "https://example.com/post"

ARTICLE_HTML = """<!doctype html>
<html><head>
<title>Fallback title</title>
<meta property="og:title" content="Pinned title">
<meta name="description" content="A short description.">
<link rel="canonical" href="/canonical-post">
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Article", "datePublished": "2026-05-02T03:04:05Z"}
</script>
</head><body>
<nav>menu</nav>
<article><h1>Pinned title</h1>
<p>This article body is deliberately longer than two hundred characters so that the
quality gate accepts it. It covers the retrieval gateway, caching semantics, SSRF
protection, robots handling, and the difference between a discovery layer and a
structured source. The extractor should keep this paragraph and drop navigation.</p>
</article>
<footer>footer</footer>
</body></html>"""


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr("app.url_guard._resolve_addresses", fake_resolve)


def make_client(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> TestClient:
    def build(_settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.main.build_http_client", build)
    return TestClient(create_app(settings))


def page_handler(
    page: Callable[[httpx.Request], httpx.Response],
    *,
    robots: str = "User-agent: *\nAllow: /",
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots, headers={"content-type": "text/plain"})
        return page(request)

    return handler


def html_page(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        text=ARTICLE_HTML,
        headers={"content-type": "text/html; charset=utf-8"},
    )


@pytest.fixture
def fetch_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with make_client(settings, monkeypatch, page_handler(html_page)) as client:
        yield client


def test_fetch_extracts_article_with_traceable_metadata(fetch_client: TestClient) -> None:
    response = fetch_client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["url"] == FETCH_URL
    assert body["final_url"] == FETCH_URL
    assert body["status"] == 200
    assert body["title"] == "Pinned title"
    assert body["description"] == "A short description."
    assert body["canonical_url"] == "https://example.com/canonical-post"
    assert body["published_at"] == "2026-05-02T03:04:05Z"
    assert "retrieval gateway" in body["text"]
    assert "menu" not in body["text"]
    assert body["text_chars"] == len(body["text"])
    assert body["content_hash"] == hashlib.sha256(body["text"].encode("utf-8")).hexdigest()
    assert body["source_url"] == FETCH_URL
    assert body["sources"] == [{"name": "http", "status": "ok", "error": None}]
    assert body["cached"] is False
    assert body["truncated"] is False
    assert body["fetched_at"]


def test_fetch_pins_validated_ip_and_keeps_host_header(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        seen.append(request)
        return html_page(request)

    with make_client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 200
    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].url.port in (None, 443)
    assert seen[0].headers["host"] == "example.com"


def test_fetch_follows_redirect_and_reports_final_url(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def page(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return html_page(request)

    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": "https://example.com/old"}, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["url"] == "https://example.com/old"
    assert body["final_url"] == "https://example.com/new"
    assert body["source_url"] == "https://example.com/new"


def test_fetch_rejects_redirect_loop(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def page(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/loop"})

    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": "https://example.com/loop"}, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "https://example.com:8080/post",
        "ftp://example.com/post",
        "https://user:pass@example.com/post",
    ],
)
def test_fetch_rejects_unsafe_targets(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, text="unexpected")

    with make_client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/fetch", params={"url": url}, headers=AUTH)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert calls == []


def test_fetch_requires_url(fetch_client: TestClient) -> None:
    response = fetch_client.get("/v1/fetch", headers=AUTH)

    assert response.status_code == 422
    assert "url" in response.json()["error"]["message"]


def test_fetch_requires_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(settings, monkeypatch, page_handler(html_page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_fetch_maps_not_found(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        page_handler(lambda _request: httpx.Response(404)),
    ) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_fetch_maps_timeout(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    def page(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("too slow")

    monkeypatch.setattr("app.adapters.web_fetch._backoff", _no_backoff)
    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "upstream_unavailable"


@pytest.mark.parametrize(
    ("upstream_status", "expected_status", "expected_code"),
    [
        (403, 503, "access_blocked"),
        (451, 503, "access_blocked"),
        (429, 503, "upstream_rate_limited"),
        (500, 502, "upstream_unavailable"),
        (503, 502, "upstream_unavailable"),
    ],
)
def test_fetch_maps_upstream_status(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    upstream_status: int,
    expected_status: int,
    expected_code: str,
) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.adapters.web_fetch._backoff", _no_backoff)
    with make_client(
        settings,
        monkeypatch,
        page_handler(lambda _request: httpx.Response(upstream_status)),
    ) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code


def test_fetch_proceeds_when_robots_unreachable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return html_page(request)

    with make_client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 200
    assert response.json()["title"] == "Pinned title"


def test_fetch_blocks_anti_bot_page(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = (
        "<html><head><title>Just a moment...</title></head>"
        "<body>Enable JavaScript and cookies to continue</body></html>"
    )

    def page(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=blocked, headers={"content-type": "text/html"})

    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "access_blocked"


def test_fetch_rejects_navigation_shell(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = "<html><body><nav>home | products | about</nav><footer>copyright</footer></body></html>"

    def page(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=shell, headers={"content-type": "text/html"})

    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_fetch_rejects_unsupported_content_type(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def page(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"%PDF-1.7", headers={"content-type": "application/pdf"})

    with make_client(settings, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_content_type"


def test_fetch_respects_robots_disallow(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        page_handler(html_page, robots="User-agent: *\nDisallow: /private"),
    ) as client:
        response = client.get(
            "/v1/fetch", params={"url": "https://example.com/private"}, headers=AUTH
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "robots_blocked"


def test_fetch_truncates_large_response(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_body = (
        "<html><head><title>T</title></head><body><article><p>"
        + "alpha beta gamma delta " * 100
        + "</p></article></body></html>"
    )

    def page(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=long_body.encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    limited = settings.model_copy(update={"fetch_max_bytes": 300, "fetch_min_text_chars": 10})
    with make_client(limited, monkeypatch, page_handler(page)) as client:
        response = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert response.status_code == 200
    assert response.json()["truncated"] is True


def test_fetch_hits_cache(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    page_calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        page_calls.append(1)
        return html_page(request)

    with make_client(settings, monkeypatch, handler) as client:
        first = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)
        second = client.get("/v1/fetch", params={"url": FETCH_URL}, headers=AUTH)

    assert first.json()["cached"] is False
    assert second.json()["cached"] is True
    assert second.json()["fetched_at"] == first.json()["fetched_at"]
    assert second.json()["content_hash"] == first.json()["content_hash"]
    assert len(page_calls) == 1
