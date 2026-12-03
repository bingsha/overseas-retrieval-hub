"""`/v1/oss/search` 接口测试：鉴权、参数校验、成功响应与上游错误映射。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

GITHUB_REPO = {
    "full_name": "fastapi/fastapi",
    "html_url": "https://github.com/fastapi/fastapi",
    "default_branch": "master",
    "description": "FastAPI framework",
    "stargazers_count": 80000,
    "forks_count": 7000,
    "open_issues_count": 700,
    "language": "Python",
    "license": {"spdx_id": "MIT"},
    "topics": ["fastapi", "python"],
    "archived": False,
    "created_at": "2018-12-08T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
    "pushed_at": "2026-01-01T00:00:00Z",
}

AUTH = {"Authorization": "Bearer test-token"}
SEARCH_PARAMS = {"provider": "github", "repository": "fastapi/fastapi"}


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
def search_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=GITHUB_REPO, headers={"etag": 'W/"abc"'}),
    ) as client:
        yield client


def test_oss_search_returns_repository(search_client: TestClient) -> None:
    response = search_client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == SEARCH_PARAMS
    assert body["partial"] is False
    assert body["degraded"] is False
    assert body["sources"] == [{"name": "github", "status": "ok", "error": None}]

    result = body["results"][0]
    assert result["source"] == "github"
    assert result["full_name"] == "fastapi/fastapi"
    assert result["url"] == "https://github.com/fastapi/fastapi"
    assert result["default_branch"] == "master"
    assert result["license_spdx"] == "MIT"
    assert result["metadata"]["etag"] == 'W/"abc"'
    datetime.fromisoformat(result["fetched_at"].replace("Z", "+00:00"))


def test_oss_search_requires_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings, monkeypatch, lambda _request: httpx.Response(200, json=GITHUB_REPO)
    ) as client:
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_oss_search_rejects_unknown_provider(search_client: TestClient) -> None:
    response = search_client.get(
        "/v1/oss/search",
        params={"provider": "gitlab", "repository": "fastapi/fastapi"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_rejects_malformed_repository(search_client: TestClient) -> None:
    response = search_client.get(
        "/v1/oss/search",
        params={"provider": "github", "repository": "fastapi"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_wraps_missing_parameter(search_client: TestClient) -> None:
    response = search_client.get(
        "/v1/oss/search",
        params={"provider": "github"},
        headers=AUTH,
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_request"
    assert "repository" in body["error"]["message"]


def test_oss_search_maps_upstream_not_found(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(404, json={"message": "Not Found"}),
    ) as client:
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["upstream_status"] == 404


def test_oss_search_maps_rate_limit(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(
            403,
            json={"message": "API rate limit exceeded"},
            headers={"x-ratelimit-remaining": "0"},
        ),
    ) as client:
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"


def test_oss_search_maps_upstream_server_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _no_backoff(_attempt: int) -> None:
        return None

    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(500, json={"message": "boom"}),
    ) as client:
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
