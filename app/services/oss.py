"""OSS retrieval orchestration."""

from __future__ import annotations

import httpx

from app.adapters.github import GitHubAdapter
from app.config import Settings
from app.models.oss import OssSearchQuery, OssSearchResponse, SourceStatus


class OssService:
    def __init__(self, github: GitHubAdapter) -> None:
        self._github = github

    async def search_repository(self, repository: str) -> OssSearchResponse:
        result = await self._github.get_repository(repository)
        return OssSearchResponse(
            query=OssSearchQuery(provider="github", repository=result.full_name),
            results=[result],
            sources=[SourceStatus(name="github", status="ok")],
        )


def build_oss_service(client: httpx.AsyncClient, settings: Settings) -> OssService:
    token = settings.github_token.get_secret_value() or None
    adapter = GitHubAdapter(client, base_url=settings.github_base_url, token=token)
    return OssService(adapter)
