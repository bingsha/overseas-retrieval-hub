"""缓存接入 API 层测试：新鲜命中、过期回源、上游临时失败回退 stale、缓存禁用。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

AUTH = {"Authorization": "Bearer test-token"}
SEARCH_PARAMS = {"provider": "github", "repository": "fastapi/fastapi"}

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
}

OPENALEX_RESPONSE = {
    "meta": {"count": 1},
    "results": [
        {
            "id": "https://openalex.org/W2741809807",
            "doi": "https://doi.org/10.48550/arXiv.1706.03762",
            "title": "Attention Is All You Need",
            "publication_year": 2017,
            "type": "preprint",
            "authorships": [],
            "open_access": {"is_oa": False, "oa_status": "closed"},
        }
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


def _expire_cache(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE cache_entries SET expires_at = ?", ("1999-01-01T00:00:00+00:00",))
        conn.commit()


async def _no_backoff(_attempt: int) -> None:
    return None


@pytest.fixture
def counting_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=GITHUB_REPO, headers={"etag": '"abc"'})

    calls: list[str] = []

    def counting(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return handler(request)

    with make_client(settings, monkeypatch, counting) as client:
        client.calls = calls  # type: ignore[attr-defined]
        yield client


def test_second_identical_request_hits_cache(counting_client: TestClient) -> None:
    first = counting_client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
    second = counting_client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert first.status_code == 200
    assert first.json()["results"][0]["cached"] is False
    assert second.status_code == 200
    assert second.json()["results"][0]["cached"] is True
    assert second.json()["results"][0]["stale"] is False
    assert len(counting_client.calls) == 1  # type: ignore[attr-defined]
    # 缓存命中保留原始抓取时间，不用当前时间冒充实时数据
    assert second.json()["results"][0]["fetched_at"] == first.json()["results"][0]["fetched_at"]


def test_different_parameters_bypass_cache(counting_client: TestClient) -> None:
    counting_client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
    counting_client.get(
        "/v1/oss/search",
        params={"provider": "github", "repository": "encode/httpx"},
        headers=AUTH,
    )

    assert len(counting_client.calls) == 2  # type: ignore[attr-defined]


def test_expired_cache_triggers_refetch(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json=GITHUB_REPO)

    with make_client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
        _expire_cache(settings.sqlite_path)
        second = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert second.status_code == 200
    assert second.json()["results"][0]["cached"] is False
    assert len(calls) == 2


def test_expired_cache_serves_stale_on_upstream_failure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=GITHUB_REPO)
        return httpx.Response(500, json={"message": "boom"})

    with make_client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
        first_fetched_at = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH).json()[
            "results"
        ][0]["fetched_at"]
        _expire_cache(settings.sqlite_path)
        stale = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert stale.status_code == 200
    result = stale.json()["results"][0]
    assert result["cached"] is True
    assert result["stale"] is True
    assert result["full_name"] == "fastapi/fastapi"
    assert result["fetched_at"] == first_fetched_at


def test_upstream_not_found_does_not_serve_stale(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=GITHUB_REPO)
        return httpx.Response(404, json={"message": "Not Found"})

    with make_client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
        _expire_cache(settings.sqlite_path)
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_cache_can_be_disabled(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    disabled = settings.model_copy(update={"cache_enabled": False})
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=GITHUB_REPO)

    with make_client(disabled, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
        second = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    assert second.json()["results"][0]["cached"] is False
    assert len(calls) == 2


def test_scholar_search_hits_cache(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=OPENALEX_RESPONSE)

    scholar_params = {"provider": "openalex", "query": "attention"}
    with make_client(settings, monkeypatch, handler) as client:
        first = client.get("/v1/scholar/search", params=scholar_params, headers=AUTH)
        second = client.get("/v1/scholar/search", params=scholar_params, headers=AUTH)

    assert first.json()["results"][0]["cached"] is False
    assert second.json()["results"][0]["cached"] is True
    assert len(calls) == 1


def test_cached_github_releases_roundtrip(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = {
        "id": 1,
        "tag_name": "v1.0.0",
        "name": "1.0.0",
        "html_url": "https://github.com/fastapi/fastapi/releases/tag/v1.0.0",
        "body": "notes",
        "draft": False,
        "prerelease": False,
    }
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=[release])

    params = {**SEARCH_PARAMS, "kind": "releases"}
    with make_client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=params, headers=AUTH)
        second = client.get("/v1/oss/search", params=params, headers=AUTH)

    body = second.json()
    assert body["results"][0]["tag_name"] == "v1.0.0"
    assert body["results"][0]["cached"] is True
    assert len(calls) == 1


def test_cached_code_file_roundtrip(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    text = "# title\n"
    payload = {
        "type": "file",
        "encoding": "base64",
        "size": len(text),
        "path": "README.md",
        "content": base64.b64encode(text.encode()).decode(),
        "sha": "blob-1",
    }
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=payload)

    params = {
        "provider": "github",
        "kind": "code",
        "repository": "encode/httpx",
        "commit_sha": "b" * 40,
        "path": "README.md",
    }
    with make_client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=params, headers=AUTH)
        second = client.get("/v1/oss/search", params=params, headers=AUTH)

    result = second.json()["results"][0]
    assert result["content"] == text
    assert result["cached"] is True
    assert len(calls) == 1
