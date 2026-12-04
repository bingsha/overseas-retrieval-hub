"""评审回归用例：路径穿越、错误映射、缓存键、租约、限流指纹与缓存清理。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.adapters.deps_dev import DepsDevAdapter
from app.adapters.github import GitHubAdapter
from app.adapters.osv import OsvAdapter
from app.api.deps import require_token
from app.config import Settings
from app.errors import ApiError, ErrorCode
from app.main import create_app
from app.models.tasks import JobCreate, JobType
from app.store.cache import CacheStore
from app.store.jobs import JobStore
from app.store.schema import init_db

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
AUTH = {"Authorization": "Bearer test-token"}
SEARCH_PARAMS = {"provider": "github", "repository": "fastapi/fastapi"}
REPO = {
    "full_name": "fastapi/fastapi",
    "html_url": "https://github.com/fastapi/fastapi",
    "default_branch": "master",
    "description": "FastAPI framework",
    "stargazers_count": 80000,
    "forks_count": 7000,
    "open_issues_count": 700,
    "language": "Python",
    "license": {"spdx_id": "MIT"},
    "topics": ["fastapi"],
    "archived": False,
}
RELEASE = {
    "id": 1,
    "tag_name": "v1.0.0",
    "name": "1.0.0",
    "html_url": "https://github.com/fastapi/fastapi/releases/tag/v1.0.0",
    "body": "notes",
    "draft": False,
    "prerelease": False,
}
OPENALEX = {
    "meta": {"count": 1},
    "results": [
        {
            "id": "https://openalex.org/W1",
            "doi": None,
            "title": "A paper",
            "publication_year": 2024,
            "type": "article",
            "authorships": [],
            "open_access": {"is_oa": False, "oa_status": "closed"},
        }
    ],
}


def _client(settings: Settings, monkeypatch: pytest.MonkeyPatch, handler) -> TestClient:
    def build(_settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.main.build_http_client", build)
    return TestClient(create_app(settings))


async def _no_backoff(_attempt: int) -> None:
    return None


# --- F1: 路径点段穿越 -------------------------------------------------------


async def test_github_adapter_rejects_dot_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GitHubAdapter(client, base_url="https://api.github.com")
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_file("owner/name", "a" * 40, "../../other/repo/file")

    assert error.value.status_code == 400
    assert error.value.code is ErrorCode.INVALID_REQUEST
    assert calls == []


def test_api_rejects_dot_segment_path(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={})

    params = {
        "provider": "github",
        "kind": "code",
        "repository": "owner/name",
        "commit_sha": "a" * 40,
        "path": "../../other/repo/file",
    }
    with _client(settings, monkeypatch, handler) as client:
        response = client.get("/v1/oss/search", params=params, headers=AUTH)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert calls == []


# --- F7 / F10: 上游错误映射 -------------------------------------------------


def _github_adapter(handler) -> tuple[GitHubAdapter, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GitHubAdapter(client, base_url="https://api.github.com"), client


async def test_github_429_without_headers_maps_to_rate_limited() -> None:
    adapter, client = _github_adapter(lambda _r: httpx.Response(429, json={"message": "slow"}))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.UPSTREAM_RATE_LIMITED


async def test_github_401_maps_to_server_misconfigured() -> None:
    adapter, client = _github_adapter(
        lambda _r: httpx.Response(401, json={"message": "Bad credentials"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.get_repository("fastapi/fastapi")

    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.SERVER_MISCONFIGURED


async def test_osv_endpoint_404_maps_to_misconfigured() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(404, json={"message": "404"}))
    )
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.31.0")

    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.SERVER_MISCONFIGURED


# --- F9 / 提问 3: OSV 分页与 range 语义 -------------------------------------


def _osv_vuln(vuln_id: str, ranges: list[dict]) -> dict:
    return {
        "id": vuln_id,
        "affected": [{"package": {"ecosystem": "PyPI", "name": "requests"}, "ranges": ranges}],
    }


async def test_osv_pagination_merges_pages() -> None:
    pages = [
        {
            "vulns": [_osv_vuln("V1", [])],
            "next_page_token": "page-2",
        },
        {"vulns": [_osv_vuln("V2", [])]},
    ]
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=pages[len(bodies) - 1])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        result = await adapter.query("PyPI", "requests", "2.31.0")

    assert [item.id for item in result.vulnerabilities] == ["V1", "V2"]
    assert len(bodies) == 2
    assert bodies[1]["page_token"] == "page-2"  # noqa: S105 - 测试夹具中的分页令牌


async def test_osv_git_range_does_not_pollute_fixed_versions() -> None:
    ranges = [
        {"type": "GIT", "events": [{"fixed": "deadbeef"}]},
        {"type": "ECOSYSTEM", "events": [{"fixed": "2.31.0"}]},
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"vulns": [_osv_vuln("V1", ranges)]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        result = await adapter.query("PyPI", "requests", "2.0.0")

    assert result.vulnerabilities[0].fixed_versions == ["2.31.0"]


async def test_osv_matches_pypi_names_by_pep503() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        vuln = _osv_vuln("V1", [{"type": "ECOSYSTEM", "events": [{"fixed": "2.31.0"}]}])
        vuln["affected"][0]["package"]["name"] = "My.Package"
        return httpx.Response(200, json={"vulns": [vuln]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        result = await adapter.query("PyPI", "my-package", "2.0.0")

    assert result.vulnerabilities[0].fixed_versions == ["2.31.0"]


# --- 提问 2: deps.dev 依赖端点降级 -----------------------------------------


async def test_deps_dev_dependency_404_marks_partial() -> None:
    version = {"versionKey": {"system": "PYPI", "name": "requests", "version": "2.31.0"}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(404, json={"message": "not supported"})
        return httpx.Response(200, json=version)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = DepsDevAdapter(client, base_url="https://api.deps.dev")
    async with client:
        result = await adapter.get_package_version("PyPI", "requests", "2.31.0")

    assert result.dependencies == []
    assert result.metadata.dependencies_partial is True


# --- 提问 1: 租约过期后不可完成 --------------------------------------------


def _job_spec() -> JobCreate:
    return JobCreate(
        job_type=JobType.EXTRACT_TEXT,
        payload={"url": "https://example.org/a"},
        source_url="https://example.org/a",
    )


def test_complete_rejects_expired_lease(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"
    init_db(db)
    store = JobStore(db)
    job, _ = store.enqueue(_job_spec(), now=NOW)
    store.lease(owner="worker-1", limit=1, lease_seconds=30, now=NOW)

    assert (
        store.complete(
            job.id,
            owner="worker-1",
            result={"ok": True},
            now=NOW + timedelta(seconds=31),
        )
        is False
    )
    assert store.get(job.id) is not None
    assert store.get(job.id).status.value == "leased"  # type: ignore[union-attr]


# --- F11: 缓存键必须覆盖全部查询参数 ---------------------------------------


def test_release_limit_changes_cache_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=[RELEASE])

    with _client(settings, monkeypatch, handler) as client:
        base = {**SEARCH_PARAMS, "kind": "releases"}
        client.get("/v1/oss/search", params={**base, "limit": 1}, headers=AUTH)
        client.get("/v1/oss/search", params={**base, "limit": 5}, headers=AUTH)

    assert len(calls) == 2


def test_commit_sha_changes_cache_key(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    text = "# title\n"
    payload = {
        "type": "file",
        "encoding": "base64",
        "size": len(text),
        "path": "README.md",
        "content": base64.b64encode(text.encode()).decode(),
        "sha": "blob-1",
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=payload)

    params = {
        "provider": "github",
        "kind": "code",
        "repository": "owner/name",
        "path": "README.md",
    }
    with _client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params={**params, "commit_sha": "a" * 40}, headers=AUTH)
        client.get("/v1/oss/search", params={**params, "commit_sha": "b" * 40}, headers=AUTH)

    assert len(calls) == 2


def test_scholar_open_access_changes_cache_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=OPENALEX)

    with _client(settings, monkeypatch, handler) as client:
        base = {"provider": "openalex", "query": "retrieval"}
        client.get("/v1/scholar/search", params={**base, "open_access_only": "true"}, headers=AUTH)
        client.get("/v1/scholar/search", params={**base, "open_access_only": "false"}, headers=AUTH)

    assert len(calls) == 2


# --- F5: stale 必须显式降级 ------------------------------------------------


def test_stale_response_marks_degraded_and_source_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=REPO)
        return httpx.Response(500, json={"message": "boom"})

    with _client(settings, monkeypatch, handler) as client:
        client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)
        with closing(sqlite3.connect(settings.sqlite_path)) as conn:
            conn.execute("UPDATE cache_entries SET expires_at = ?", ("1999-01-01T00:00:00+00:00",))
            conn.commit()
        response = client.get("/v1/oss/search", params=SEARCH_PARAMS, headers=AUTH)

    body = response.json()
    assert body["degraded"] is True
    assert body["sources"][0]["status"] == "failed"
    assert body["results"][0]["stale"] is True


# --- F8: 非 ASCII Authorization --------------------------------------------


def test_non_ascii_authorization_returns_401() -> None:
    # uvicorn 按 latin-1 解码请求头，畸形头会以非 ASCII str 抵达 compare_digest。
    settings = Settings(_env_file=None, api_token="test-token")
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"authorization", b"Bearer t\xf6k\xe9n")],
            "app": app,
        }
    )

    with pytest.raises(ApiError) as error:
        asyncio.run(require_token(request, authorization="Bearer tökén"))

    assert error.value.status_code == 401
    assert error.value.code is ErrorCode.UNAUTHORIZED


def test_caller_fingerprint_depends_on_token() -> None:
    async def fingerprint(api_token: str) -> str:
        settings = Settings(_env_file=None, api_token=api_token)
        app = SimpleNamespace(state=SimpleNamespace(settings=settings))
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"authorization", f"Bearer {api_token}".encode())],
            "app": app,
        }
        request = Request(scope)
        await require_token(request, authorization=f"Bearer {api_token}")
        return request.state.caller_id

    first = asyncio.run(fingerprint("token-a"))
    second = asyncio.run(fingerprint("token-b"))

    assert first == hashlib.sha256(b"token-a").hexdigest()[:16]
    assert first != second


# --- F3: 过期缓存清理 ------------------------------------------------------


def test_purge_expired_keeps_permanent_entries(tmp_path: Path) -> None:
    db = tmp_path / "cache.db"
    init_db(db)
    store = CacheStore(db)
    store.set(
        "short",
        source="github",
        source_id="repo:a/b",
        source_url="https://github.com/a/b",
        payload="{}",
        ttl_seconds=60,
        now=NOW,
    )
    store.set(
        "forever",
        source="github",
        source_id="code:a/b",
        source_url="https://github.com/a/b/blob/x",
        payload="{}",
        ttl_seconds=None,
        now=NOW,
    )

    removed = store.purge_expired(now=NOW + timedelta(seconds=61))

    assert removed == 1
    assert store.get("short") is None
    assert store.get("forever") is not None


# --- F11: 覆盖率门禁默认阈值 -----------------------------------------------


def test_coverage_gate_default_threshold() -> None:
    import importlib.util

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "coverage_gate_default", root / ".agents" / "scripts" / "coverage_gate.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.DEFAULT_THRESHOLD == 80.0


# --- N1 / N5: OSV 解析守卫与截断标记 ---------------------------------------


async def test_osv_non_list_vulns_is_parse_error() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"vulns": "oops"}))
    )
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.query("PyPI", "requests", "2.31.0")

    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.PARSE_FAILED


async def test_osv_range_without_events_does_not_crash() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"vulns": [_osv_vuln("V1", [{"type": "ECOSYSTEM"}])]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        result = await adapter.query("PyPI", "requests", "2.31.0")

    assert result.vulnerabilities[0].fixed_versions == []


async def test_osv_marks_truncated_after_page_limit() -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            json={"vulns": [_osv_vuln(f"V{len(calls)}", [])], "next_page_token": "more"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OsvAdapter(client, base_url="https://api.osv.dev")
    async with client:
        result = await adapter.query("PyPI", "requests", "2.31.0")

    assert len(calls) == 3
    assert result.metadata.truncated is True
    assert len(result.vulnerabilities) == 3
