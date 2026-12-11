"""`/v1/web/search` 接口测试：provider 选择、缓存、空结果与上游错误映射。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

AUTH = {"Authorization": "Bearer test-token"}
SEARCH_PARAMS = {"provider": "searxng", "query": "searxng json api", "language": "en", "limit": "5"}

SEARXNG_RESPONSE = {
    "query": "searxng json api",
    "results": [
        {
            "title": "Search API — SearXNG Documentation",
            "url": "https://docs.searxng.org/dev/search_api.html",
            "content": "SearXNG can return JSON when the format parameter is enabled.",
            "engine": "duckduckgo",
            "engines": ["duckduckgo", "google"],
            "score": 3.5,
            "publishedDate": "2026-05-01T00:00:00+00:00",
        },
        {
            "title": "SearXNG settings",
            "url": "https://docs.searxng.org/admin/settings.html",
            "content": "Enable the json format in settings.yml.",
        },
    ],
}

DEEPSEEK_RESPONSE = {
    "results": [
        {
            "rerank_score": 2.4,
            "title": "DeepSeek V4 model released",
            "url": "https://example.com/deepseek-v4",
            "snippet": "DeepSeek V4 is now available.",
            "summary": "DeepSeek has released the V4 model with tool calling.",
            "content": "",
            "site_name": "Example News",
            "site_icon": "https://example.com/favicon.ico",
            "date": "2026-06-01T00:00:00+00:00",
            "authority": 3,
        }
    ]
}


def make_client(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> TestClient:
    def build(_settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.main.build_http_client", build)
    return TestClient(create_app(settings))


def searx_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"searxng_base_url": "http://searx.local"})


def deepseek_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "deepseek_base_url": "https://api.deepseek.test",
            "deepseek_api_key": SecretStr("ds-key"),
        }
    )


def both_settings(settings: Settings) -> Settings:
    return deepseek_settings(searx_settings(settings))


SEARXNG_OUTAGE = {"results": [], "unresponsive_engines": [["google", "timeout"]]}


@pytest.fixture
def searx_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_RESPONSE),
    ) as client:
        yield client


def test_searxng_search_returns_results(searx_client: TestClient) -> None:
    response = searx_client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == {
        "provider": "searxng",
        "query": "searxng json api",
        "language": "en",
        "limit": 5,
        "language_applied": True,
        "question": None,
    }
    assert body["sources"] == [{"name": "searxng", "status": "ok", "error": None}]
    assert body["reason"] is None
    assert len(body["results"]) == 2

    first = body["results"][0]
    assert first["source"] == "searxng"
    assert first["url"] == "https://docs.searxng.org/dev/search_api.html"
    assert first["source_url"] == first["url"]
    assert first["snippet"].startswith("SearXNG can return JSON")
    assert first["published_at"] == "2026-05-01T00:00:00Z"
    assert first["metadata"]["engines"] == ["duckduckgo", "google"]
    assert first["metadata"]["score"] == 3.5
    assert first["cached"] is False


def test_searxng_request_forwards_language_and_trims_limit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SEARXNG_RESPONSE)

    with make_client(searx_settings(settings), monkeypatch, handler) as client:
        response = client.get(
            "/v1/web/search", params={**SEARCH_PARAMS, "limit": "1"}, headers=AUTH
        )

    assert response.status_code == 200
    assert len(response.json()["results"]) == 1
    assert seen[0].url.params["q"] == "searxng json api"
    assert seen[0].url.params["language"] == "en"
    assert seen[0].url.params["format"] == "json"


def test_deepseek_search_maps_provider_fields(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    params = {"provider": "deepseek", "query": "deepseek v4", "language": "en", "limit": "5"}
    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        response = client.get("/v1/web/search", params=params, headers=AUTH)

    assert response.status_code == 200
    first = response.json()["results"][0]
    assert first["source"] == "deepseek"
    assert first["summary"].startswith("DeepSeek has released")
    assert first["metadata"]["authority"] == 3
    assert first["metadata"]["rerank_score"] == 2.4
    assert first["metadata"]["site_name"] == "Example News"

    assert seen[0].method == "POST"
    assert seen[0].headers["authorization"] == "Bearer ds-key"
    payload = json.loads(seen[0].content)
    assert payload == {"query": "deepseek v4 lang:en", "count": 5, "need_content": False}


def test_web_search_requires_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_RESPONSE),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_web_search_rejects_unknown_provider(searx_client: TestClient) -> None:
    response = searx_client.get(
        "/v1/web/search",
        params={**SEARCH_PARAMS, "provider": "google"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_web_search_requires_query(searx_client: TestClient) -> None:
    response = searx_client.get(
        "/v1/web/search",
        params={"provider": "searxng"},
        headers=AUTH,
    )

    assert response.status_code == 422
    assert "query" in response.json()["error"]["message"]


def test_web_search_rejects_invalid_language(searx_client: TestClient) -> None:
    response = searx_client.get(
        "/v1/web/search",
        params={**SEARCH_PARAMS, "language": "english!"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_web_search_empty_results_have_reason(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json={"results": []}),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["reason"]


def test_searxng_missing_results_field_is_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json={"query": "x"}),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_searxng_missing_result_title_is_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"results": [{"url": "https://example.com"}]}
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=payload),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_searxng_non_json_response_is_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(
            200, text="<html>json format disabled</html>", headers={"content-type": "text/html"}
        ),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_searxng_rate_limit_is_mapped(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(429, json={"error": "slow down"}),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"


def test_searxng_not_configured(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_RESPONSE),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "server_misconfigured"


def test_deepseek_not_configured(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=DEEPSEEK_RESPONSE),
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": "deepseek"},
            headers=AUTH,
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "server_misconfigured"


@pytest.mark.parametrize(
    ("upstream_status", "expected_status", "expected_code"),
    [
        (401, 503, "server_misconfigured"),
        (402, 503, "server_misconfigured"),
        (403, 503, "access_blocked"),
        (404, 404, "not_found"),
        (429, 503, "upstream_rate_limited"),
        (504, 504, "upstream_unavailable"),
        (500, 502, "upstream_unavailable"),
    ],
)
def test_deepseek_maps_upstream_status(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    upstream_status: int,
    expected_status: int,
    expected_code: str,
) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.adapters.deepseek_search._backoff", _no_backoff)
    with make_client(
        deepseek_settings(settings), monkeypatch, _status_handler(upstream_status)
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": "deepseek v4"},
            headers=AUTH,
        )

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code


def _status_handler(status: int) -> Callable[[httpx.Request], httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "upstream"}})

    return handler


def test_deepseek_missing_result_title_is_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"results": [{"url": "https://example.com/deepseek-v4"}]}
    with make_client(
        deepseek_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=payload),
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": "deepseek v4"},
            headers=AUTH,
        )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_deepseek_drops_lang_operator_near_query_cap(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    query_120 = "alpha" * 24  # 恰好 120 字符，8 字符的 " lang:en" 后缀仍能放下
    query_121 = query_120 + "a"
    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        boundary = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": query_120, "language": "en-US"},
            headers=AUTH,
        )
        over_cap = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": query_121, "language": "en-US"},
            headers=AUTH,
        )

    assert boundary.status_code == 200
    assert over_cap.status_code == 200
    assert json.loads(seen[0].content)["query"] == f"{query_120} lang:en"
    assert json.loads(seen[1].content)["query"] == query_121


def test_web_search_normalises_language_case(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SEARXNG_RESPONSE)

    with make_client(searx_settings(settings), monkeypatch, handler) as client:
        response = client.get(
            "/v1/web/search",
            params={**SEARCH_PARAMS, "language": "EN"},
            headers=AUTH,
        )

    assert response.status_code == 200
    assert response.json()["query"]["language"] == "en"
    assert seen[0].url.params["language"] == "en"


def test_web_search_hits_cache(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=SEARXNG_RESPONSE)

    with make_client(searx_settings(settings), monkeypatch, handler) as client:
        first = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)
        second = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert first.json()["results"][0]["cached"] is False
    assert second.json()["results"][0]["cached"] is True
    assert second.json()["results"][0]["fetched_at"] == (first.json()["results"][0]["fetched_at"])
    assert len(calls) == 1


SEARXNG_DEGRADED_RESPONSE = {
    "query": "searxng json api",
    "results": [
        {
            "title": "Search API — SearXNG Documentation",
            "url": "https://docs.searxng.org/dev/search_api.html",
            "content": "SearXNG can return JSON when the format parameter is enabled.",
        }
    ],
    "unresponsive_engines": [["duckduckgo", "timeout"], ["google", "CAPTCHA"]],
}


def test_searxng_all_engines_unresponsive_is_upstream_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"results": [], "unresponsive_engines": [["google", "timeout"]]}
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=payload),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_searxng_partial_engines_marked_degraded(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_DEGRADED_RESPONSE),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is True
    assert body["reason"] is None
    assert body["sources"][0]["status"] == "ok"
    assert "duckduckgo: timeout" in body["sources"][0]["error"]
    assert len(body["results"]) == 1


def test_searxng_malformed_unresponsive_engines_is_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"results": [], "unresponsive_engines": "google: timeout"}
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=payload),
    ) as client:
        response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_searxng_empty_results_are_not_cached(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"results": []})

    with make_client(searx_settings(settings), monkeypatch, handler) as client:
        for _ in range(2):
            response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)
            assert response.status_code == 200
            assert response.json()["reason"]

    assert len(calls) == 2


def test_deepseek_empty_results_are_not_cached(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"results": []})

    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        for _ in range(2):
            response = client.get(
                "/v1/web/search",
                params={"provider": "deepseek", "query": "deepseek v4"},
                headers=AUTH,
            )
            assert response.status_code == 200
            assert response.json()["reason"]

    assert len(calls) == 2


def test_searxng_degraded_results_are_not_cached(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=SEARXNG_DEGRADED_RESPONSE)

    with make_client(searx_settings(settings), monkeypatch, handler) as client:
        for _ in range(2):
            response = client.get("/v1/web/search", params=SEARCH_PARAMS, headers=AUTH)
            assert response.status_code == 200
            assert response.json()["degraded"] is True

    assert len(calls) == 2


def test_deepseek_language_applied_flag(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    query_120 = "alpha" * 24
    query_121 = query_120 + "a"
    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        applied = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": query_120, "language": "en-US"},
            headers=AUTH,
        )
        dropped = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": query_121, "language": "en-US"},
            headers=AUTH,
        )
        no_language = client.get(
            "/v1/web/search",
            params={"provider": "deepseek", "query": "deepseek v4"},
            headers=AUTH,
        )

    assert applied.json()["query"]["language_applied"] is True
    assert dropped.json()["query"]["language_applied"] is False
    assert no_language.json()["query"]["language_applied"] is None
    assert json.loads(seen[1].content)["query"] == query_121


def test_searxng_language_applied_flag(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_RESPONSE),
    ) as client:
        with_language = client.get(
            "/v1/web/search", params={**SEARCH_PARAMS, "language": "en"}, headers=AUTH
        )
        without = client.get(
            "/v1/web/search",
            params={"provider": "searxng", "query": "searxng json api"},
            headers=AUTH,
        )

    assert with_language.json()["query"]["language_applied"] is True
    assert without.json()["query"]["language_applied"] is None


def test_deepseek_question_is_passed_through(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    params = {
        "provider": "deepseek",
        "query": "searxng json api",
        "question": "how do I enable the searxng json format",
    }
    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        response = client.get("/v1/web/search", params=params, headers=AUTH)

    assert response.status_code == 200
    assert json.loads(seen[0].content)["ori_question"] == params["question"]
    assert response.json()["query"]["question"] == params["question"]


def test_searxng_rejects_question(searx_client: TestClient) -> None:
    response = searx_client.get(
        "/v1/web/search",
        params={**SEARCH_PARAMS, "question": "why"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_question_blank_is_rejected(searx_client: TestClient) -> None:
    response = searx_client.get(
        "/v1/web/search",
        params={**SEARCH_PARAMS, "question": "   "},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_question_participates_in_cache_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    base = {"provider": "deepseek", "query": "searxng json api"}
    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        client.get("/v1/web/search", params={**base, "question": "q1"}, headers=AUTH)
        client.get("/v1/web/search", params={**base, "question": "q1"}, headers=AUTH)
        client.get("/v1/web/search", params={**base, "question": "q2"}, headers=AUTH)

    assert len(calls) == 2


def _dual_handler(
    searx_payload: object, calls: dict[str, int]
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            calls["deepseek"] += 1
            return httpx.Response(200, json=DEEPSEEK_RESPONSE)
        calls["searxng"] += 1
        return httpx.Response(200, json=searx_payload)

    return handler


def test_auto_uses_searxng_when_healthy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_RESPONSE),
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api", "language": "en"},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["query"]["provider"] == "auto"
    assert body["results"][0]["source"] == "searxng"
    assert body["degraded"] is False
    assert body["sources"] == [{"name": "searxng", "status": "ok", "error": None}]


def test_auto_falls_back_to_deepseek_on_searxng_outage(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, int] = {"searxng": 0, "deepseek": 0}
    with make_client(
        both_settings(settings), monkeypatch, _dual_handler(SEARXNG_OUTAGE, calls)
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api"},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["query"]["provider"] == "auto"
    assert body["degraded"] is True
    assert body["results"][0]["source"] == "deepseek"
    assert body["sources"][0]["name"] == "searxng"
    assert body["sources"][0]["status"] == "failed"
    assert "unresponsive" in body["sources"][0]["error"]
    assert body["sources"][1] == {"name": "deepseek", "status": "ok", "error": None}


def test_auto_hints_when_fallback_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        searx_settings(settings),
        monkeypatch,
        lambda _request: httpx.Response(200, json=SEARXNG_OUTAGE),
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api"},
            headers=AUTH,
        )

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "upstream_unavailable"
    assert "DEEPSEEK_API_KEY" in body["error"]["message"]


def test_auto_serves_deepseek_when_searxng_unconfigured(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DEEPSEEK_RESPONSE)

    with make_client(deepseek_settings(settings), monkeypatch, handler) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api"},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is True
    assert body["results"][0]["source"] == "deepseek"
    assert body["sources"][0]["name"] == "searxng"
    assert body["sources"][0]["status"] == "failed"
    assert "SEARXNG_BASE_URL" in body["sources"][0]["error"]
    assert body["sources"][1]["status"] == "ok"
    assert all(request.method == "POST" for request in seen)


def test_auto_both_unconfigured_is_misconfigured(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=DEEPSEEK_RESPONSE),
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api"},
            headers=AUTH,
        )

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "server_misconfigured"
    assert "SEARXNG_BASE_URL" in body["error"]["message"]
    assert "DEEPSEEK_API_KEY" in body["error"]["message"]


def test_auto_empty_searxng_results_do_not_hit_deepseek(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, int] = {"searxng": 0, "deepseek": 0}
    with make_client(
        both_settings(settings), monkeypatch, _dual_handler({"results": []}, calls)
    ) as client:
        response = client.get(
            "/v1/web/search",
            params={"provider": "auto", "query": "searxng json api"},
            headers=AUTH,
        )

    assert response.status_code == 200
    assert response.json()["reason"]
    assert calls["searxng"] == 1
    assert calls["deepseek"] == 0


def test_auto_fallback_responses_are_not_cached(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, int] = {"searxng": 0, "deepseek": 0}
    with make_client(
        both_settings(settings), monkeypatch, _dual_handler(SEARXNG_OUTAGE, calls)
    ) as client:
        for _ in range(2):
            response = client.get(
                "/v1/web/search",
                params={"provider": "auto", "query": "searxng json api"},
                headers=AUTH,
            )
            assert response.status_code == 200
            assert response.json()["degraded"] is True

    assert calls["searxng"] == 2
    assert calls["deepseek"] == 2
