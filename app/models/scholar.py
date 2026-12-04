"""Pydantic models for scholarly retrieval."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ScholarSearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openalex"] = "openalex"
    query: str
    open_access_only: bool = False
    limit: int = 10


class ScholarMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_count: int | None = None


class OpenAlexWorkResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["openalex"] = "openalex"
    id: str
    source_url: str
    url: str
    title: str
    doi: str | None = None
    publication_year: int | None = None
    type: str | None = None
    authors: list[str] = Field(default_factory=list)
    is_open_access: bool = False
    oa_status: str | None = None
    open_access_url: str | None = None
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: ScholarMetadata = Field(default_factory=ScholarMetadata)


class ScholarSourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None


class ScholarSearchResponse(BaseModel):
    query: ScholarSearchQuery
    results: list[OpenAlexWorkResult]
    sources: list[ScholarSourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> ScholarSearchResponse:
        """Flag every result with how it was served."""
        for result in self.results:
            result.cached = cached
            result.stale = stale
        return self
