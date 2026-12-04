"""OSS retrieval orchestration with TTL caching and upstream throttling."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.adapters.deps_dev import DepsDevAdapter
from app.adapters.github import GitHubAdapter
from app.adapters.osv import OsvAdapter
from app.models.oss import (
    DEPS_DEV_SYSTEMS,
    OssDepsDevQuery,
    OssGithubCodeQuery,
    OssGithubQuery,
    OssGithubReleasesQuery,
    OssOsvQuery,
    OssSearchResponse,
    SourceStatus,
)
from app.services.caching import make_cache_key, serve_cached

if TYPE_CHECKING:
    import httpx

    from app.config import Settings
    from app.rate_limit import UpstreamLimiter
    from app.store.cache import CacheStore


class OssService:
    def __init__(
        self,
        github: GitHubAdapter,
        osv: OsvAdapter,
        deps_dev: DepsDevAdapter,
        *,
        cache: CacheStore | None = None,
        limiter: UpstreamLimiter | None = None,
    ) -> None:
        self._github = github
        self._osv = osv
        self._deps_dev = deps_dev
        self._cache = cache
        self._limiter = limiter

    async def _throttle(self, source: str) -> None:
        if self._limiter is not None:
            await self._limiter.acquire(source)

    async def search_repository(self, repository: str) -> OssSearchResponse:
        namespace = "oss:github:repository"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(namespace, repository=repository),
            parse=OssSearchResponse.model_validate_json,
            fetch=lambda: self._fetch_repository(repository),
            source="github",
            source_id=f"repo:{repository}",
            source_url=f"https://github.com/{repository}",
        )

    async def _fetch_repository(self, repository: str) -> OssSearchResponse:
        await self._throttle("github")
        result = await self._github.get_repository(repository)
        return OssSearchResponse(
            query=OssGithubQuery(provider="github", repository=result.full_name),
            results=[result],
            sources=[SourceStatus(name="github", status="ok")],
        )

    async def search_releases(self, repository: str, limit: int) -> OssSearchResponse:
        namespace = "oss:github:releases"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(namespace, repository=repository, limit=limit),
            parse=OssSearchResponse.model_validate_json,
            fetch=lambda: self._fetch_releases(repository, limit),
            source="github",
            source_id=f"releases:{repository}",
            source_url=f"https://github.com/{repository}/releases",
        )

    async def _fetch_releases(self, repository: str, limit: int) -> OssSearchResponse:
        await self._throttle("github")
        results = await self._github.get_releases(repository, limit)
        return OssSearchResponse(
            query=OssGithubReleasesQuery(
                provider="github",
                kind="releases",
                repository=repository,
                limit=limit,
            ),
            results=list(results),
            sources=[SourceStatus(name="github", status="ok")],
            reason=None if results else "no releases found",
        )

    async def search_code(
        self,
        repository: str,
        commit_sha: str,
        path: str,
    ) -> OssSearchResponse:
        namespace = "oss:github:code"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(
                namespace,
                repository=repository,
                commit_sha=commit_sha,
                path=path,
            ),
            parse=OssSearchResponse.model_validate_json,
            fetch=lambda: self._fetch_code(repository, commit_sha, path),
            source="github",
            source_id=f"code:{repository}@{commit_sha}:{path}",
            source_url=f"https://github.com/{repository}/blob/{commit_sha}/{path}",
        )

    async def _fetch_code(
        self,
        repository: str,
        commit_sha: str,
        path: str,
    ) -> OssSearchResponse:
        await self._throttle("github")
        result = await self._github.get_file(repository, commit_sha, path)
        return OssSearchResponse(
            query=OssGithubCodeQuery(
                provider="github",
                kind="code",
                repository=repository,
                commit_sha=commit_sha,
                path=path,
            ),
            results=[result],
            sources=[SourceStatus(name="github", status="ok")],
        )

    async def search_osv(
        self,
        ecosystem: str,
        package: str,
        version: str | None,
    ) -> OssSearchResponse:
        namespace = "oss:osv"
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(
                namespace,
                ecosystem=ecosystem,
                package=package,
                version=version,
            ),
            parse=OssSearchResponse.model_validate_json,
            fetch=lambda: self._fetch_osv(ecosystem, package, version),
            source="osv",
            source_id=f"{ecosystem}/{package}@{version or '*'}",
            source_url="https://osv.dev/list",
        )

    async def _fetch_osv(
        self,
        ecosystem: str,
        package: str,
        version: str | None,
    ) -> OssSearchResponse:
        await self._throttle("osv")
        result = await self._osv.query(ecosystem, package, version)
        return OssSearchResponse(
            query=OssOsvQuery(
                provider="osv",
                ecosystem=ecosystem,
                package=package,
                version=version,
            ),
            results=[result],
            sources=[SourceStatus(name="osv", status="ok")],
            partial=result.metadata.truncated,
        )

    async def search_deps_dev(
        self,
        ecosystem: str,
        package: str,
        version: str,
    ) -> OssSearchResponse:
        namespace = "oss:deps.dev"
        system = DEPS_DEV_SYSTEMS.get(ecosystem.strip().lower(), ecosystem)
        return await serve_cached(
            self._cache,
            namespace=namespace,
            cache_key=make_cache_key(
                namespace,
                ecosystem=system,
                package=package,
                version=version,
            ),
            parse=OssSearchResponse.model_validate_json,
            fetch=lambda: self._fetch_deps_dev(system, package, version),
            source="deps.dev",
            source_id=f"{system}/{package}@{version}",
            source_url=f"https://deps.dev/{system}/{package}/{version}",
        )

    async def _fetch_deps_dev(
        self,
        system: str,
        package: str,
        version: str,
    ) -> OssSearchResponse:
        await self._throttle("deps.dev")
        result = await self._deps_dev.get_package_version(system, package, version)
        return OssSearchResponse(
            query=OssDepsDevQuery(
                provider="deps.dev",
                ecosystem=system,
                package=package,
                version=version,
            ),
            results=[result],
            sources=[SourceStatus(name="deps.dev", status="ok")],
            partial=result.metadata.dependencies_partial,
        )


def build_oss_service(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    cache: CacheStore | None = None,
    limiter: UpstreamLimiter | None = None,
) -> OssService:
    token = settings.github_token.get_secret_value() or None
    return OssService(
        GitHubAdapter(client, base_url=settings.github_base_url, token=token),
        OsvAdapter(client, base_url=settings.osv_base_url),
        DepsDevAdapter(client, base_url=settings.deps_dev_base_url),
        cache=cache,
        limiter=limiter,
    )
