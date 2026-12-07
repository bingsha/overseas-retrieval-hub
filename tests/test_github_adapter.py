"""GitHub 仓库适配器测试：正常映射、契约缺字段、404、限流、5xx、超时。"""

from __future__ import annotations

import base64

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


async def test_get_repository_follows_same_host_redirect() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/repos/tiangolo/typer":
            return httpx.Response(
                301,
                headers={"location": "https://api.github.com/repositories/229937405"},
            )
        assert request.url.path == "/repositories/229937405"
        return httpx.Response(200, json=GITHUB_REPO)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_repository("tiangolo/typer")

    assert seen == [
        "https://api.github.com/repos/tiangolo/typer",
        "https://api.github.com/repositories/229937405",
    ]
    assert result.full_name == "fastapi/fastapi"


async def test_get_repository_rejects_cross_host_redirect() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            301,
            headers={"location": "https://evil.example.com/repositories/1"},
        )

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("tiangolo/typer")

    assert calls == 1
    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert "redirect" in error.value.message.lower()
    assert error.value.upstream_status == 301


async def test_get_repository_rejects_redirect_with_invalid_port() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(
            301,
            headers={"location": "https://api.github.com:not-a-port/repositories/1"},
        )
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("tiangolo/typer")

    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_get_repository_rejects_redirect_without_location() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(301))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("tiangolo/typer")

    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert "Location" in error.value.message
    assert error.value.upstream_status == 301


async def test_get_repository_rejects_non_json_response() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(200, text="<html>nope</html>"),
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.code is ErrorCode.PARSE_FAILED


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

CODE_SHA = "a" * 40
CODE_TEXT = "# httpx\n\nA client.\n"
CODE_PAYLOAD = {
    "type": "file",
    "encoding": "base64",
    "size": len(CODE_TEXT),
    "name": "README.md",
    "path": "README.md",
    "content": base64.b64encode(CODE_TEXT.encode("utf-8")).decode("ascii") + "\n",
    "sha": "blob-sha-1",
    "html_url": "https://github.com/encode/httpx/blob/master/README.md",
}


async def test_get_releases_maps_release_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/fastapi/fastapi/releases"
        assert request.url.params.get("per_page") == "2"
        return httpx.Response(200, json=[GITHUB_RELEASE], headers={"etag": 'W/"rel"'})

    adapter, client = make_adapter(handler)
    async with client:
        releases = await adapter.get_releases("fastapi/fastapi", limit=2)

    assert len(releases) == 1
    release = releases[0]
    assert release.source == "github"
    assert release.repository == "fastapi/fastapi"
    assert release.release_id == 123456
    assert release.tag_name == "v1.0.0"
    assert release.title == "1.0.0"
    assert release.url == "https://github.com/fastapi/fastapi/releases/tag/v1.0.0"
    assert release.source_url == release.url
    assert release.published_at is not None
    assert release.metadata.etag == 'W/"rel"'
    assert release.fetched_at.tzinfo is not None


async def test_get_releases_returns_empty_list() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=[]))
    async with client:
        releases = await adapter.get_releases("fastapi/fastapi")

    assert releases == []


async def test_get_releases_rejects_release_without_tag() -> None:
    payload = dict(GITHUB_RELEASE)
    payload.pop("tag_name")

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=[payload]))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_releases("fastapi/fastapi")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "tag_name" in error.value.message


async def test_get_releases_maps_not_found() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(404, json={"message": "Not Found"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_releases("missing/repo")

    assert error.value.status_code == 404
    assert error.value.code is ErrorCode.NOT_FOUND
    assert error.value.upstream_status == 404


async def test_get_file_maps_content_and_permanent_link() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/encode/httpx/contents/README.md"
        assert request.url.params.get("ref") == CODE_SHA
        return httpx.Response(200, json=CODE_PAYLOAD, headers={"etag": 'W/"file"'})

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_file("encode/httpx", CODE_SHA, "README.md")

    assert result.source == "github"
    assert result.repository == "encode/httpx"
    assert result.commit_sha == CODE_SHA
    assert result.path == "README.md"
    assert result.title == "README.md"
    assert result.content == CODE_TEXT
    assert result.size == len(CODE_TEXT)
    assert result.blob_sha == "blob-sha-1"
    assert result.url == f"https://github.com/encode/httpx/blob/{CODE_SHA}/README.md"
    assert result.source_url == result.url
    assert result.metadata.etag == 'W/"file"'
    assert result.fetched_at.tzinfo is not None


async def test_get_file_keeps_nested_path_in_permanent_link() -> None:
    payload = dict(CODE_PAYLOAD, name="index.md", path="docs/index.md")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=payload)

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.get_file("encode/httpx", CODE_SHA, "docs/index.md")

    assert seen == ["/repos/encode/httpx/contents/docs/index.md"]
    assert result.url == f"https://github.com/encode/httpx/blob/{CODE_SHA}/docs/index.md"


async def test_get_file_rejects_directory_payload() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=[]))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("encode/httpx", CODE_SHA, "docs")

    assert error.value.status_code == 400
    assert error.value.code is ErrorCode.INVALID_REQUEST


async def test_get_file_rejects_missing_content() -> None:
    payload = dict(CODE_PAYLOAD)
    payload.pop("content")

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("encode/httpx", CODE_SHA, "README.md")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "content" in error.value.message


async def test_get_file_rejects_unsupported_encoding() -> None:
    payload = dict(CODE_PAYLOAD, encoding="none")

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("encode/httpx", CODE_SHA, "README.md")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "encoding" in error.value.message


async def test_get_file_rejects_binary_content() -> None:
    payload = dict(
        CODE_PAYLOAD,
        content=base64.b64encode(b"\xff\xfe\x00").decode("ascii"),
        size=3,
    )

    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("encode/httpx", CODE_SHA, "README.md")

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "UTF-8" in error.value.message


async def test_get_file_maps_not_found() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(404, json={"message": "Not Found"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("encode/httpx", CODE_SHA, "missing.md")

    assert error.value.status_code == 404
    assert error.value.code is ErrorCode.NOT_FOUND
