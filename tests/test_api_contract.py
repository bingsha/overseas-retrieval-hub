"""契约元信息端点与弃用/退役机制的测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.api.deprecation import DEPRECATED_PATHS, RETIRED_PATHS, DeprecatedPath
from app.api.routes.oss import GITHUB_KINDS
from app.api.routes.oss import SUPPORTED_PROVIDERS as OSS_PROVIDERS
from app.api.routes.scholar import SUPPORTED_PROVIDERS as SCHOLAR_PROVIDERS
from app.api.routes.web import SUPPORTED_PROVIDERS as WEB_PROVIDERS
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.config import Settings

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_meta_requires_token(client: TestClient) -> None:
    response = client.get("/v1/meta")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_meta_reports_contract(client: TestClient) -> None:
    response = client.get("/v1/meta", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["api_version"] == 1
    assert body["service_version"] == __version__
    endpoints = {endpoint["path"]: endpoint for endpoint in body["endpoints"]}
    assert set(endpoints) == {
        "/v1/ecommerce/listing",
        "/v1/ecommerce/search",
        "/v1/egress",
        "/v1/fetch",
        "/v1/health",
        "/v1/oss/search",
        "/v1/scholar/search",
        "/v1/web/search",
    }

    oss_params = {param["name"]: param for param in endpoints["/v1/oss/search"]["params"]}
    assert set(oss_params) == {
        "provider",
        "kind",
        "repository",
        "ecosystem",
        "package",
        "version",
        "commit_sha",
        "path",
        "limit",
    }
    assert oss_params["provider"]["enum"] == sorted(OSS_PROVIDERS)
    assert oss_params["kind"]["enum"] == sorted(GITHUB_KINDS)
    assert oss_params["repository"]["required_when"] == "provider=github"
    assert oss_params["commit_sha"]["required_when"] == "kind=code"

    scholar_params = {param["name"]: param for param in endpoints["/v1/scholar/search"]["params"]}
    assert set(scholar_params) == {"provider", "query", "open_access_only", "limit"}
    assert scholar_params["provider"]["enum"] == sorted(SCHOLAR_PROVIDERS)
    assert scholar_params["query"]["required"] is True

    ecommerce_params = {
        param["name"]: param for param in endpoints["/v1/ecommerce/search"]["params"]
    }
    assert set(ecommerce_params) == {"provider", "marketplace", "asin", "refresh"}
    assert ecommerce_params["provider"]["enum"] == ["amazon_page"]
    assert ecommerce_params["marketplace"]["enum"] == ["amazon_us"]
    assert ecommerce_params["asin"]["required"] is True

    listing_params = {
        param["name"]: param for param in endpoints["/v1/ecommerce/listing"]["params"]
    }
    assert set(listing_params) == {"provider", "marketplace", "asin", "refresh"}
    assert listing_params["asin"]["required"] is True

    assert endpoints["/v1/egress"]["params"] == []

    web_params = {param["name"]: param for param in endpoints["/v1/web/search"]["params"]}
    assert set(web_params) == {"provider", "query", "language", "question", "limit"}
    assert web_params["provider"]["enum"] == sorted(WEB_PROVIDERS)
    assert web_params["query"]["required"] is True

    fetch_params = {param["name"]: param for param in endpoints["/v1/fetch"]["params"]}
    assert set(fetch_params) == {"url"}
    assert fetch_params["url"]["required"] is True


def test_deprecated_path_gets_dates_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = DeprecatedPath(
        deprecated_at=datetime(2026, 12, 7, tzinfo=UTC),
        sunset_at=datetime(2027, 1, 6, tzinfo=UTC),
    )
    monkeypatch.setitem(DEPRECATED_PATHS, "/v1/health", entry)

    response = client.get("/v1/health", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["Deprecation"] == f"@{int(entry.deprecated_at.timestamp())}"
    assert response.headers["Sunset"] == "Wed, 06 Jan 2027 00:00:00 GMT"


def test_retired_path_returns_426_with_upgrade_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(RETIRED_PATHS, "/v1/oss/search", "https://example.com/v2/oss/search")

    response = client.get("/v1/oss/search?provider=github&repository=a/b", headers=AUTH)

    assert response.status_code == 426
    error = response.json()["error"]
    assert error["code"] == "endpoint_retired"
    assert error["upgrade_url"] == "https://example.com/v2/oss/search"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["Link"] == (
        '<https://example.com/v2/oss/search>; rel="successor-version"'
    )


def test_deprecated_path_keeps_headers_when_auth_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = DeprecatedPath(
        deprecated_at=datetime(2026, 12, 7, tzinfo=UTC),
        sunset_at=datetime(2027, 1, 6, tzinfo=UTC),
    )
    monkeypatch.setitem(DEPRECATED_PATHS, "/v1/health", entry)

    response = client.get("/v1/health")

    assert response.status_code == 401
    assert response.headers["Deprecation"] == f"@{int(entry.deprecated_at.timestamp())}"
    assert response.headers["Sunset"] == "Wed, 06 Jan 2027 00:00:00 GMT"


def test_deprecated_path_rejects_naive_dates() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        DeprecatedPath(
            deprecated_at=datetime(2026, 12, 7),  # 故意构造 naive 时间
            sunset_at=datetime(2027, 1, 6, tzinfo=UTC),
        )


def test_deprecated_path_normalises_offsets() -> None:
    offset = timezone(timedelta(hours=8))
    entry = DeprecatedPath(
        deprecated_at=datetime(2026, 12, 7, 8, tzinfo=offset),
        sunset_at=datetime(2027, 1, 6, 8, tzinfo=offset),
    )

    assert entry.deprecated_at == datetime(2026, 12, 7, 0, tzinfo=UTC)
    assert entry.sunset_at == datetime(2027, 1, 6, 0, tzinfo=UTC)


def test_meta_covers_all_v1_get_routes(client: TestClient) -> None:
    body = client.get("/v1/meta", headers=AUTH).json()
    declared = {endpoint["path"] for endpoint in body["endpoints"]}
    spec = client.app.openapi()
    routes = {
        path
        for path, operations in spec["paths"].items()
        if path.startswith("/v1/") and path != "/v1/meta" and "get" in operations
    }

    assert declared == routes


def test_meta_params_match_openapi(client: TestClient) -> None:
    body = client.get("/v1/meta", headers=AUTH).json()
    spec = client.app.openapi()

    for endpoint in body["endpoints"]:
        declared = {param["name"] for param in endpoint["params"]}
        parameters = spec["paths"][endpoint["path"]]["get"].get("parameters", [])
        documented = {param["name"] for param in parameters if param["in"] == "query"}
        assert declared == documented, endpoint["path"]


def test_paths_without_registration_get_no_deprecation_headers(client: TestClient) -> None:
    response = client.get("/v1/health", headers=AUTH)

    assert response.status_code == 200
    assert "Deprecation" not in response.headers
    assert "Sunset" not in response.headers
