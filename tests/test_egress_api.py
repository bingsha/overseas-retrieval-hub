"""`/v1/egress` 测试：鉴权、进程内缓存、上游失败与解析失败映射。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models.health import EgressResponse
from app.services.egress import EgressCache

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

AUTH = {"Authorization": "Bearer test-token"}
IPINFO_BODY = {"ip": "203.0.113.10", "country": "US", "region": "California"}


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
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json=IPINFO_BODY),
    ) as test_client:
        yield test_client


def test_egress_returns_probe_and_uses_in_process_cache(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=IPINFO_BODY)

    with make_client(settings, monkeypatch, handler) as test_client:
        first = test_client.get("/v1/egress", headers=AUTH)
        second = test_client.get("/v1/egress", headers=AUTH)

    assert first.status_code == 200
    body = first.json()
    assert body["ip"] == "203.0.113.10"
    assert body["country"] == "US"
    assert body["region"] == "California"
    assert body["source_url"] == "https://ipinfo.io/json"
    assert body["cached"] is False
    assert second.json()["cached"] is True
    assert calls == 1


def test_egress_upstream_unreachable_maps_upstream_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with make_client(settings, monkeypatch, handler) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_egress_timeout_maps_504(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with make_client(settings, monkeypatch, handler) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_egress_upstream_error_status_maps_upstream_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(500, text="down"),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_egress_invalid_upstream_url_maps_upstream_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured = Settings(
        _env_file=None,
        api_token="test-token",
        log_level="ERROR",
        sqlite_path=settings.sqlite_path,
        egress_url="ftp://example.com/json",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.UnsupportedProtocol("ftp://example.com/json")

    with make_client(configured, monkeypatch, handler) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert "ftp://" not in response.text


def test_egress_bad_encoding_maps_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(
            200,
            content=b"not-gzip",
            headers={"content-encoding": "gzip"},
        ),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_egress_invalid_json_maps_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, text="not json"),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_egress_missing_ip_maps_parse_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(
        settings,
        monkeypatch,
        lambda _request: httpx.Response(200, json={"country": "US"}),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "parse_failed"


def test_egress_source_url_strips_credentials_and_query(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured = Settings(
        _env_file=None,
        api_token="test-token",
        log_level="ERROR",
        sqlite_path=settings.sqlite_path,
        egress_url="https://user:secret@ipinfo.io/json?token=abc",
    )

    with make_client(
        configured,
        monkeypatch,
        lambda _request: httpx.Response(200, json=IPINFO_BODY),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 200
    assert response.json()["source_url"] == "https://ipinfo.io/json"
    assert "secret" not in response.text
    assert "token=abc" not in response.text


def test_egress_requires_token(client: TestClient) -> None:
    response = client.get("/v1/egress")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_egress_fails_closed_without_server_token(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    unconfigured = Settings(
        _env_file=None,
        api_token="",
        log_level="ERROR",
        sqlite_path=settings.sqlite_path,
    )

    with make_client(
        unconfigured,
        monkeypatch,
        lambda _request: httpx.Response(200, json=IPINFO_BODY),
    ) as test_client:
        response = test_client.get("/v1/egress", headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "server_misconfigured"


def test_egress_cache_expires_after_ttl() -> None:
    clock = {"now": 0.0}
    cache = EgressCache(clock=lambda: clock["now"])
    cache.set(
        EgressResponse(
            ip="203.0.113.10",
            country="US",
            region=None,
            source_url="https://ipinfo.io/json",
            fetched_at=datetime(2026, 12, 10, tzinfo=UTC),
        )
    )

    assert cache.get() is not None
    clock["now"] = 61
    assert cache.get() is None
