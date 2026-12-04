from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def make_client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with make_client(settings) as test_client:
        yield test_client


def test_healthz_is_public(client: TestClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"]
    datetime.fromisoformat(body["time"].replace("Z", "+00:00"))
    assert response.headers["X-Request-ID"]


def test_v1_health_requires_token(client: TestClient) -> None:
    response = client.get("/v1/health")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    body = response.json()
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]
    assert "test-token" not in response.text


def test_v1_health_rejects_wrong_token(client: TestClient) -> None:
    response = client.get("/v1/health", headers={"Authorization": "Bearer wrong"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_v1_health_accepts_configured_token(client: TestClient) -> None:
    response = client.get("/v1/health", headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_caller_request_id_is_echoed(client: TestClient) -> None:
    response = client.get(
        "/v1/health",
        headers={"Authorization": "Bearer wrong", "X-Request-ID": "caller-request-id"},
    )

    assert response.headers["X-Request-ID"] == "caller-request-id"
    assert response.json()["error"]["request_id"] == "caller-request-id"


def test_missing_server_token_fails_closed(tmp_path: Path) -> None:
    unconfigured = Settings(
        _env_file=None,
        api_token="",
        log_level="ERROR",
        sqlite_path=tmp_path / "retrieval.db",
    )

    with make_client(unconfigured) as test_client:
        response = test_client.get("/v1/health", headers={"Authorization": "Bearer anything"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "server_misconfigured"


def test_shared_http_client_lives_for_app_lifespan(settings: Settings) -> None:
    test_client = make_client(settings)

    with test_client:
        http_client = test_client.app.state.http_client
        assert isinstance(http_client, httpx.AsyncClient)
        assert not http_client.is_closed

    assert http_client.is_closed
