"""GitHub 仓库适配器测试：正常映射、契约缺字段、404、限流、5xx、超时。"""

from __future__ import annotations

import httpx
import pytest

from app.adapters.github import GitHubAdapter
from app.errors import ApiError, ErrorCode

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


async def _no_backoff(_attempt: int) -> None:
    return None


def make_adapter(handler, *, token: str | None = None) -> tuple[GitHubAdapter, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GitHubAdapter(client, base_url="https://api.github.com", token=token)
    return adapter, client


async def test_get_repository_maps_public_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/fastapi/fastapi"
        assert request.headers["accept"] == "application/vnd.github+json"
        return httpx.Response(200, json=GITHUB_REPO, headers={"etag": 'W/"abc"'})

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_repository("fastapi/fastapi")

    assert result.source == "github"
    assert result.full_name == "fastapi/fastapi"
    assert result.url == "https://github.com/fastapi/fastapi"
    assert result.source_url == "https://github.com/fastapi/fastapi"
    assert result.default_branch == "master"
    assert result.stars == 80000
    assert result.license_spdx == "MIT"
    assert result.topics == ["fastapi", "python"]
    assert result.metadata.etag == 'W/"abc"'
    assert result.fetched_at.tzinfo is not None


async def test_get_repository_sends_token_only_when_configured() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json=GITHUB_REPO)

    with_token, client = make_adapter(handler, token="gh-test")
    async with client:
        await with_token.get_repository("fastapi/fastapi")

    without_token, client = make_adapter(handler, token=None)
    async with client:
        await without_token.get_repository("fastapi/fastapi")

    assert seen == ["Bearer gh-test", None]


async def test_get_repository_rejects_missing_required_field() -> None:
    payload = dict(GITHUB_REPO)
    payload.pop("default_branch")

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "default_branch" in error.value.message


async def test_get_repository_maps_not_found() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(404, json={"message": "Not Found"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("missing/repo")

    assert error.value.status_code == 404
    assert error.value.code is ErrorCode.NOT_FOUND
    assert error.value.upstream_status == 404


async def test_get_repository_retries_rate_limit_then_succeeds(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, json={"message": "slow down"})
        return httpx.Response(200, json=GITHUB_REPO)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_repository("fastapi/fastapi")

    assert calls == 2
    assert result.full_name == "fastapi/fastapi"


async def test_get_repository_maps_rate_limited_403(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    handler = lambda _request: httpx.Response(  # noqa: E731
        403,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0"},
    )
    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.UPSTREAM_RATE_LIMITED
    assert error.value.upstream_status == 403


async def test_get_repository_retries_then_maps_server_error(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"message": "boom"})

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert calls == 3
    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert error.value.upstream_status == 500


async def test_get_repository_maps_timeout(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.status_code == 504
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_get_repository_rejects_non_json_response() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(200, text="<html>nope</html>"),
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.code is ErrorCode.PARSE_FAILED
