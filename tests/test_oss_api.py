"""`/v1/oss/search` 接口测试：鉴权、参数校验、成功响应与上游错误映射。"""

from __future__ import annotations

import base64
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


OSV_PARAMS = {
    "provider": "osv",
    "ecosystem": "PyPI",
    "package": "requests",
    "version": "2.0.0",
}
OSV_RESPONSE = {
    "vulns": [
        {
            "id": "GHSA-j8r2-6x86-q33q",
            "summary": "Uncontrolled Resource Consumption in requests",
            "aliases": ["CVE-2023-32681"],
            "published": "2023-05-26T00:00:00Z",
            "modified": "2024-01-01T00:00:00Z",
            "affected": [
                {
                    "package": {"ecosystem": "PyPI", "name": "requests"},
                    "ranges": [
                        {
                            "type": "ECOSYSTEM",
                            "events": [{"introduced": "0"}, {"fixed": "2.31.0"}],
                        }
                    ],
                }
            ],
        }
    ]
}

DEPS_DEV_PARAMS = {
    "provider": "deps.dev",
    "ecosystem": "PYPI",
    "package": "requests",
    "version": "2.31.0",
}
DEPS_DEV_VERSION = {
    "versionKey": {"system": "PYPI", "name": "requests", "version": "2.31.0"},
    "publishedAt": "2023-05-22T15:12:17Z",
    "isDefault": True,
    "licenses": ["Apache-2.0"],
}
DEPS_DEV_DEPENDENCIES = {
    "nodes": [
        {
            "versionKey": {"system": "PYPI", "name": "requests", "version": "2.31.0"},
            "relation": "SELF",
        },
        {
            "versionKey": {"system": "PYPI", "name": "certifi", "version": "2023.5.7"},
            "relation": "DIRECT",
        },
    ],
    "edges": [],
}


def test_oss_search_returns_osv_vulnerabilities(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=OSV_RESPONSE),
    ) as client:
        response = client.get("/v1/oss/search", params=OSV_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == OSV_PARAMS
    assert body["sources"] == [{"name": "osv", "status": "ok", "error": None}]

    result = body["results"][0]
    assert result["source"] == "osv"
    assert result["package"] == "requests"
    assert result["ecosystem"] == "PyPI"
    assert result["version"] == "2.0.0"
    assert result["url"] == result["source_url"]
    vulnerability = result["vulnerabilities"][0]
    assert vulnerability["id"] == "GHSA-j8r2-6x86-q33q"
    assert vulnerability["fixed_versions"] == ["2.31.0"]
    assert result["metadata"]["vulnerability_count"] == 1


def test_oss_search_returns_empty_osv_vulnerabilities(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json={}),
    ) as client:
        response = client.get("/v1/oss/search", params=OSV_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["results"][0]["vulnerabilities"] == []
    assert body["sources"][0]["status"] == "ok"


def test_oss_search_osv_requires_package(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=OSV_RESPONSE),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={"provider": "osv", "ecosystem": "PyPI"},
            headers=AUTH,
        )

    assert response.status_code == 422
    assert "package" in response.json()["error"]["message"]


def test_oss_search_osv_requires_ecosystem(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=OSV_RESPONSE),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={"provider": "osv", "package": "requests"},
            headers=AUTH,
        )

    assert response.status_code == 422
    assert "ecosystem" in response.json()["error"]["message"]


def test_oss_search_maps_osv_rate_limit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(429, json={"message": "slow down"}),
    ) as client:
        response = client.get("/v1/oss/search", params=OSV_PARAMS, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"


def test_oss_search_returns_deps_dev_package(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(200, json=DEPS_DEV_DEPENDENCIES)
        return httpx.Response(200, json=DEPS_DEV_VERSION)

    with make_client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/oss/search", params=DEPS_DEV_PARAMS, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == DEPS_DEV_PARAMS
    assert body["sources"] == [{"name": "deps.dev", "status": "ok", "error": None}]

    result = body["results"][0]
    assert result["source"] == "deps.dev"
    assert result["package"] == "requests"
    assert result["version"] == "2.31.0"
    assert result["licenses"] == ["Apache-2.0"]
    assert result["dependencies"] == [
        {
            "name": "certifi",
            "version": "2023.5.7",
            "relation": "DIRECT",
            "ecosystem": "PYPI",
        }
    ]
    assert result["metadata"]["dependency_count"] == 1


def test_oss_search_rejects_unsupported_deps_dev_ecosystem(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("invalid ecosystem must not reach upstream")

    with make_client(settings, monkeypatch, fail) as client:
        response = client.get(
            "/v1/oss/search",
            params={**DEPS_DEV_PARAMS, "ecosystem": "rubygems"},
            headers=AUTH,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_deps_dev_requires_version(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=DEPS_DEV_VERSION),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={"provider": "deps.dev", "ecosystem": "PYPI", "package": "requests"},
            headers=AUTH,
        )

    assert response.status_code == 422
    assert "version" in response.json()["error"]["message"]


def test_oss_search_maps_deps_dev_not_found(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(404, json={"code": 404, "message": "not found"}),
    ) as client:
        response = client.get("/v1/oss/search", params=DEPS_DEV_PARAMS, headers=AUTH)

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["upstream_status"] == 404


GITHUB_RELEASE = {
    "id": 123456,
    "tag_name": "v1.0.0",
    "name": "1.0.0",
    "html_url": "https://github.com/fastapi/fastapi/releases/tag/v1.0.0",
    "body": "Release notes",
    "draft": False,
    "prerelease": False,
    "created_at": "2026-01-01T00:00:00Z",
    "published_at": "2026-01-02T00:00:00Z",
}

CODE_SHA = "b" * 40
CODE_TEXT = "# httpx\n\nA client.\n"
CODE_PAYLOAD = {
    "type": "file",
    "encoding": "base64",
    "size": len(CODE_TEXT),
    "name": "README.md",
    "path": "README.md",
    "content": base64.b64encode(CODE_TEXT.encode("utf-8")).decode("ascii"),
    "sha": "blob-sha-1",
}


def test_oss_search_returns_github_releases(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/fastapi/fastapi/releases"
        assert request.url.params.get("per_page") == "2"
        return httpx.Response(200, json=[GITHUB_RELEASE])

    with make_client(settings, monkeypatch, handler) as client:
        response = client.get(
            "/v1/oss/search",
            params={**SEARCH_PARAMS, "kind": "releases", "limit": "2"},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == {
        "provider": "github",
        "kind": "releases",
        "repository": "fastapi/fastapi",
        "limit": 2,
    }
    assert body["sources"] == [{"name": "github", "status": "ok", "error": None}]
    release = body["results"][0]
    assert release["tag_name"] == "v1.0.0"
    assert release["title"] == "1.0.0"
    assert release["url"] == "https://github.com/fastapi/fastapi/releases/tag/v1.0.0"
    assert release["repository"] == "fastapi/fastapi"


def test_oss_search_returns_empty_releases_with_reason(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings, monkeypatch, lambda _request: httpx.Response(200, json=[])
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={**SEARCH_PARAMS, "kind": "releases"},
            headers=AUTH,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["reason"]
    assert body["sources"][0]["status"] == "ok"


def test_oss_search_rejects_unknown_kind(search_client: TestClient) -> None:
    response = search_client.get(
        "/v1/oss/search",
        params={**SEARCH_PARAMS, "kind": "commits"},
        headers=AUTH,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_rejects_kind_for_non_github_provider(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json={}),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={**OSV_PARAMS, "kind": "releases"},
            headers=AUTH,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_returns_code_file(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/encode/httpx/contents/README.md"
        assert request.url.params.get("ref") == CODE_SHA
        return httpx.Response(200, json=CODE_PAYLOAD)

    code_params = {
        "provider": "github",
        "kind": "code",
        "repository": "encode/httpx",
        "commit_sha": CODE_SHA,
        "path": "README.md",
    }
    with make_client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/oss/search", params=code_params, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == code_params
    result = body["results"][0]
    assert result["repository"] == "encode/httpx"
    assert result["commit_sha"] == CODE_SHA
    assert result["path"] == "README.md"
    assert result["content"] == CODE_TEXT
    assert CODE_SHA in result["url"]


def test_oss_search_rejects_short_commit_sha(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("invalid sha must not reach upstream")

    with make_client(settings, monkeypatch, fail) as client:
        response = client.get(
            "/v1/oss/search",
            params={
                "provider": "github",
                "kind": "code",
                "repository": "encode/httpx",
                "commit_sha": "abc123",
                "path": "README.md",
            },
            headers=AUTH,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_oss_search_code_requires_path(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=CODE_PAYLOAD),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={
                "provider": "github",
                "kind": "code",
                "repository": "encode/httpx",
                "commit_sha": CODE_SHA,
            },
            headers=AUTH,
        )

    assert response.status_code == 422
    assert "path" in response.json()["error"]["message"]


def test_oss_search_maps_code_not_found(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(404, json={"message": "Not Found"}),
    ) as client:
        response = client.get(
            "/v1/oss/search",
            params={
                "provider": "github",
                "kind": "code",
                "repository": "encode/httpx",
                "commit_sha": CODE_SHA,
                "path": "missing.md",
            },
            headers=AUTH,
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
