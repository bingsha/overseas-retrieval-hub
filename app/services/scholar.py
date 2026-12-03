"""Scholarly retrieval orchestration."""

from __future__ import annotations

import httpx

from app.adapters.openalex import OpenAlexAdapter
from app.config import Settings
from app.models.scholar import (
    ScholarSearchQuery,
    ScholarSearchResponse,
    ScholarSourceStatus,
)


class ScholarService:
    def __init__(self, openalex: OpenAlexAdapter) -> None:
        self._openalex = openalex

    async def search(
        self,
        query: str,
        *,
        open_access_only: bool,
        limit: int,
    ) -> ScholarSearchResponse:
        results = await self._openalex.search(
            query,
            open_access_only=open_access_only,
            limit=limit,
        )
        return ScholarSearchResponse(
            query=ScholarSearchQuery(
                provider="openalex",
                query=query,
                open_access_only=open_access_only,
                limit=limit,
            ),
            results=results,
            sources=[ScholarSourceStatus(name="openalex", status="ok")],
            reason=None if results else "no results found",
        )


def build_scholar_service(client: httpx.AsyncClient, settings: Settings) -> ScholarService:
    return ScholarService(
        OpenAlexAdapter(
            client,
            base_url=settings.openalex_base_url,
            mailto=settings.openalex_mailto or None,
        )
    )
