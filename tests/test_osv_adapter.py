"""OSV 适配器测试：请求构造、字段映射、空结果、缺字段、限流、5xx、超时。"""

from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.osv import OsvAdapter
from app.errors import ApiError, ErrorCode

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
        },
        {
            "id": "PYSEC-2023-74",
            "affected": [
                {
                    "package": {"ecosystem": "PyPI", "name": "requests"},
                    "ranges": [
                        {
                            "type": "ECOSYSTEM",
                            "events": [
                                {"introduced": "2.3.0"},
                                {"fixed": "2.31.0"},
                                {"fixed": "2.32.0"},
                            ],
                        }
                    ],
                }
            ],
        },
        {
            "id": "OTHER-0001",
            "affected": [
                {
                    "package": {"ecosystem": "npm", "name": "requests"},
                    "ranges": [{"type": "ECOSYSTEM", "events": [{"fixed": "9.9.9"}]}],
                }
            ],
        },
    ]
}


def make_adapter(handler) -> tuple[OsvAdapter, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    return adapter, client


async def test_query_maps_vulnerabilities_and_fixed_versions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/query"
        assert json.loads(request.content) == {
            "package": {"name": "requests", "ecosystem": "PyPI"},
            "version": "2.0.0",
        }
        return httpx.Response(200, json=OSV_RESPONSE)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.query("PyPI", "requests", "2.0.0")

    assert result.source == "osv"
    assert result.package == "requests"
    assert result.ecosystem == "PyPI"
    assert result.version == "2.0.0"
    assert result.url == result.source_url
    assert result.metadata.vulnerability_count == 3
    assert result.fetched_at.tzinfo is not None

    first, second, third = result.vulnerabilities
    assert first.id == "GHSA-j8r2-6x86-q33q"
    assert first.url == "https://osv.dev/vulnerability/GHSA-j8r2-6x86-q33q"
    assert first.aliases == ["CVE-2023-32681"]
    assert first.summary == "Uncontrolled Resource Consumption in requests"
    assert first.fixed_versions == ["2.31.0"]
    assert second.fixed_versions == ["2.31.0", "2.32.0"]
    # 其他生态的同名包不应污染修复版本
    assert third.fixed_versions == []


async def test_query_omits_version_when_not_provided() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"package": {"name": "requests", "ecosystem": "PyPI"}}
        return httpx.Response(200, json={"vulns": []})

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.query("PyPI", "requests", None)

    assert result.version is None
    assert result.vulnerabilities == []


async def test_query_does_not_invent_vulnerabilities_for_empty_response() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, json={}))
    async with client:
        result = await adapter.query("PyPI", "requests", "2.31.0")

    assert result.vulnerabilities == []
    assert result.metadata.vulnerability_count == 0


async def test_query_rejects_vulnerability_without_id() -> None:
    payload = {"vulns": [{"summary": "missing id"}]}
    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.0.0")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "id" in error.value.message


async def test_query_maps_rate_limit_without_retry() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"message": "slow down"})

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.0.0")

    # POST 不自动重试
    assert calls == 1
    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.UPSTREAM_RATE_LIMITED
    assert error.value.upstream_status == 429


async def test_query_maps_server_error_without_retry() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"message": "boom"})

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.0.0")

    assert calls == 1
    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert error.value.upstream_status == 500


async def test_query_maps_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.0.0")

    assert error.value.status_code == 504
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_query_rejects_non_json_response() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, text="<html>nope</html>"))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.0.0")

    assert error.value.code is ErrorCode.PARSE_FAILED
