"""`/v1/scholar/search` 接口测试：鉴权、参数校验、成功响应与上游错误映射。"""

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
SEARCH_PARAMS = {
    "provider": "openalex",
    "query": "retrieval augmented generation",
    "open_access_only": "true",
    "limit": "5",
}

OPENALEX_RESPONSE = {
    "meta": {"count": 2, "page": 1, "per_page": 5},
    "results": [
        {
            "id": "https://openalex.org/W2741809807",
            "doi": "https://doi.org/10.48550/arXiv.1706.03762",
            "title": "Attention Is All You Need",
            "publication_year": 2017,
            "type": "preprint",
            "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
            "open_access": {
                "is_oa": True,
                "oa_url": "https://arxiv.org/abs/1706.03762",
                "oa_status": "green",
            },
            "primary_location": {"landing_page_url": "https://arxiv.org/abs/1706.03762"},
        },
        {
            "id": "https://openalex.org/W2963403868",
            "doi": "https://doi.org/10.1234/journal.1",
            "title": "RAG in practice",
            "publication_year": 2021,
            "type": "article",
            "authorships": [],
            "open_access": {"is_oa": False, "oa_status": "closed"},
        },
    ],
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


@pytest.fixture
def scholar_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=OPENALEX_RESPONSE),
    ) as client:
        yield client


def test_scholar_search_returns_openalex_works(scholar_client: TestClient) -> None:
    response = scholar_client.get("/v1/scholar/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == {
        "provider": "openalex",
        "query": "retrieval augmented generation",
        "open_access_only": True,
        "limit": 5,
    }
    assert body["sources"] == [{"name": "openalex", "status": "ok", "error": None}]
    assert body["reason"] is None

    first = body["results"][0]
    assert first["source"] == "openalex"
    assert first["id"] == "W2741809807"
    assert first["title"] == "Attention Is All You Need"
    assert first["doi"] == "10.48550/arxiv.1706.03762"
    assert first["publication_year"] == 2017
    assert first["open_access_url"] == "https://arxiv.org/abs/1706.03762"
    assert first["fetched_at"]

    second = body["results"][1]
    assert second["open_access_url"] is None


def test_scholar_search_requires_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=OPENALEX_RESPONSE),
    ) as client:
        response = client.get("/v1/scholar/search", params=SEARCH_PARAMS)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_scholar_search_rejects_unknown_provider(scholar_client: TestClient) -> None:
    response = scholar_client.get(
        "/v1/scholar/search",
        params={**SEARCH_PARAMS, "provider": "crossref"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_scholar_search_requires_query(scholar_client: TestClient) -> None:
    response = scholar_client.get(
        "/v1/scholar/search",
        params={"provider": "openalex"},
        headers=AUTH,
    )

    assert response.status_code == 422
    assert "query" in response.json()["error"]["message"]


def test_scholar_search_rejects_invalid_limit(scholar_client: TestClient) -> None:
    response = scholar_client.get(
        "/v1/scholar/search",
        params={**SEARCH_PARAMS, "limit": "0"},
        headers=AUTH,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_scholar_search_returns_reason_for_empty_results(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json={"meta": {"count": 0}, "results": []}),
    ) as client:
        response = client.get("/v1/scholar/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["reason"]


def test_scholar_search_maps_rate_limit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(429, json={"error": "slow down"}),
    ) as client:
        response = client.get("/v1/scholar/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"
