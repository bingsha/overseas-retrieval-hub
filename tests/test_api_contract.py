"""契约元信息端点与弃用/退役机制的测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.api.deprecation import DEPRECATED_PATHS, RETIRED_PATHS, DeprecatedPath
from app.api.routes.oss import GITHUB_KINDS
from app.api.routes.oss import SUPPORTED_PROVIDERS as OSS_PROVIDERS
from app.api.routes.scholar import SUPPORTED_PROVIDERS as SCHOLAR_PROVIDERS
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
    assert set(endpoints) == {"/v1/health", "/v1/oss/search", "/v1/scholar/search"}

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


def test_paths_without_registration_get_no_deprecation_headers(client: TestClient) -> None:
    response = client.get("/v1/health", headers=AUTH)

    assert response.status_code == 200
    assert "Deprecation" not in response.headers
    assert "Sunset" not in response.headers
