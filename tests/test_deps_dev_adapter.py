"""deps.dev 适配器测试：版本与依赖映射、生态归一、缺字段、404、限流、5xx。"""

from __future__ import annotations

import httpx
import pytest

from app.adapters.deps_dev import DepsDevAdapter
from app.errors import ApiError, ErrorCode

VERSION_RESPONSE = {
    "versionKey": {"system": "PYPI", "name": "requests", "version": "2.31.0"},
    "publishedAt": "2023-05-22T15:12:17Z",
    "isDefault": True,
    "licenses": ["Apache-2.0"],
}

DEPENDENCIES_RESPONSE = {
    "nodes": [
        {
            "versionKey": {"system": "PYPI", "name": "requests", "version": "2.31.0"},
            "relation": "SELF",
        },
        {
            "versionKey": {"system": "PYPI", "name": "certifi", "version": "2023.5.7"},
            "relation": "DIRECT",
        },
        {
            "versionKey": {"system": "PYPI", "name": "idna", "version": "3.4"},
            "relation": "INDIRECT",
        },
    ],
    "edges": [],
}


async def _no_backoff(_attempt: int) -> None:
    return None


def make_adapter(handler) -> tuple[DepsDevAdapter, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = DepsDevAdapter(client, base_url="https://api.deps.dev")
    return adapter, client


async def test_get_package_version_maps_metadata_and_dependencies() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(200, json=DEPENDENCIES_RESPONSE)
        assert request.method == "GET"
        assert request.url.path == "/v3/systems/PYPI/packages/requests/versions/2.31.0"
        return httpx.Response(200, json=VERSION_RESPONSE)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert result.source == "deps.dev"
    assert result.package == "requests"
    assert result.version == "2.31.0"
    assert result.ecosystem == "PYPI"
    assert result.url == result.source_url == "https://deps.dev/pypi/requests/2.31.0"
    assert result.is_default is True
    assert result.licenses == ["Apache-2.0"]
    assert result.published_at is not None
    assert result.fetched_at.tzinfo is not None
    assert result.metadata.dependency_count == 2
    assert [(item.name, item.relation) for item in result.dependencies] == [
        ("certifi", "DIRECT"),
        ("idna", "INDIRECT"),
    ]
    assert all(item.ecosystem == "PYPI" for item in result.dependencies)


async def test_get_package_version_normalises_ecosystem() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(200, json=DEPENDENCIES_RESPONSE)
        seen.append(request.url.path)
        return httpx.Response(200, json=VERSION_RESPONSE)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_package_version("pypi", "requests", "2.31.0")

    assert seen == ["/v3/systems/PYPI/packages/requests/versions/2.31.0"]
    assert result.ecosystem == "PYPI"


async def test_get_package_version_encodes_scoped_package() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(200, json={"nodes": []})
        seen.append(request.url.raw_path.decode())
        return httpx.Response(
            200,
            json={
                "versionKey": {"system": "NPM", "name": "@types/node", "version": "20.0.0"},
                "isDefault": False,
                "licenses": [],
            },
        )

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_package_version("NPM", "@types/node", "20.0.0")

    assert seen == ["/v3/systems/NPM/packages/%40types%2Fnode/versions/20.0.0"]
    assert result.package == "@types/node"


async def test_get_package_version_rejects_unsupported_ecosystem() -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("unsupported ecosystem must not reach upstream")

    adapter, client = make_adapter(fail)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("rubygems", "rails", "7.0.0")

    assert error.value.status_code == 400
    assert error.value.code is ErrorCode.INVALID_REQUEST


async def test_get_package_version_rejects_missing_version_key() -> None:
    payload = dict(VERSION_RESPONSE)
    payload.pop("versionKey")

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "versionKey" in error.value.message


async def test_get_package_version_rejects_dependencies_without_nodes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(200, json={"edges": []})
        return httpx.Response(200, json=VERSION_RESPONSE)

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "nodes" in error.value.message


async def test_get_package_version_maps_not_found() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(404, json={"code": 404, "message": "not found"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "missing", "0.0.0")

    assert error.value.status_code == 404
    assert error.value.code is ErrorCode.NOT_FOUND
    assert error.value.upstream_status == 404


async def test_get_package_version_maps_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"message": "slow down"})

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert calls == 3
    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.UPSTREAM_RATE_LIMITED


async def test_get_package_version_maps_server_error(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)

    adapter, client = make_adapter(
        lambda _request: httpx.Response(503, json={"message": "unavailable"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert error.value.upstream_status == 503


async def test_get_package_version_rejects_non_json_response() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, text="<html>nope</html>"))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert error.value.code is ErrorCode.PARSE_FAILED


async def test_get_package_version_maps_timeout(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_package_version("PYPI", "requests", "2.31.0")

    assert error.value.status_code == 504
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
