"""Pydantic models for OSS repository retrieval."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OssSearchQuery(BaseModel):
    provider: str
    repository: str


class OssMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    etag: str | None = None
    rate_limit_remaining: int | None = None


class OssRepositoryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["github"] = "github"
    source_url: str
    url: str
    title: str
    full_name: str
    default_branch: str
    description: str | None = None
    stars: int = 0
    forks: int = 0
    open_issues: int = 0
    language: str | None = None
    license_spdx: str | None = None
    topics: list[str] = Field(default_factory=list)
    archived: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None
    pushed_at: datetime | None = None
    fetched_at: datetime
    cached: bool = False
    metadata: OssMetadata = Field(default_factory=OssMetadata)


class SourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None


class OssSearchResponse(BaseModel):
    query: OssSearchQuery
    results: list[OssRepositoryResult]
    sources: list[SourceStatus]
    degraded: bool = False
    partial: bool = False
