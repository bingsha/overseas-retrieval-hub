"""OSS retrieval orchestration."""

from __future__ import annotations

import httpx

from app.adapters.deps_dev import DepsDevAdapter
from app.adapters.github import GitHubAdapter
from app.adapters.osv import OsvAdapter
from app.config import Settings
from app.models.oss import (
    OssDepsDevQuery,
    OssGithubCodeQuery,
    OssGithubQuery,
    OssGithubReleasesQuery,
    OssOsvQuery,
    OssSearchResponse,
    SourceStatus,
)


class OssService:
    def __init__(self, github: GitHubAdapter, osv: OsvAdapter, deps_dev: DepsDevAdapter) -> None:
        self._github = github
        self._osv = osv
        self._deps_dev = deps_dev

    async def search_repository(self, repository: str) -> OssSearchResponse:
        result = await self._github.get_repository(repository)
        return OssSearchResponse(
            query=OssGithubQuery(provider="github", repository=result.full_name),
            results=[result],
            sources=[SourceStatus(name="github", status="ok")],
        )

    async def search_releases(self, repository: str, limit: int) -> OssSearchResponse:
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
        )

    async def search_deps_dev(
        self,
        ecosystem: str,
        package: str,
        version: str,
    ) -> OssSearchResponse:
        result = await self._deps_dev.get_package_version(ecosystem, package, version)
        return OssSearchResponse(
            query=OssDepsDevQuery(
                provider="deps.dev",
                ecosystem=ecosystem,
                package=package,
                version=version,
            ),
            results=[result],
            sources=[SourceStatus(name="deps.dev", status="ok")],
        )


def build_oss_service(client: httpx.AsyncClient, settings: Settings) -> OssService:
    token = settings.github_token.get_secret_value() or None
    return OssService(
        GitHubAdapter(client, base_url=settings.github_base_url, token=token),
        OsvAdapter(client, base_url=settings.osv_base_url),
        DepsDevAdapter(client, base_url=settings.deps_dev_base_url),
    )
