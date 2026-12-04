"""Pydantic models for OSS retrieval across GitHub, OSV and deps.dev."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# deps.dev 使用大写的 system 名；调用方可以传任意大小写。
DEPS_DEV_SYSTEMS: dict[str, str] = {
    "pypi": "PYPI",
    "npm": "NPM",
    "go": "GO",
    "maven": "MAVEN",
    "cargo": "CARGO",
    "nuget": "NUGET",
}


class OssGithubQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["github"] = "github"
    repository: str


class OssOsvQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["osv"] = "osv"
    ecosystem: str
    package: str
    version: str | None = None


class OssDepsDevQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["deps.dev"] = "deps.dev"
    ecosystem: str
    package: str
    version: str


class OssGithubReleasesQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["github"] = "github"
    kind: Literal["releases"] = "releases"
    repository: str
    limit: int = 10


class OssGithubCodeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["github"] = "github"
    kind: Literal["code"] = "code"
    repository: str
    commit_sha: str
    path: str


OssSearchQuery = (
    OssGithubQuery | OssGithubReleasesQuery | OssGithubCodeQuery | OssOsvQuery | OssDepsDevQuery
)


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
    stale: bool = False
    metadata: OssMetadata = Field(default_factory=OssMetadata)


class GitHubReleaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["github"] = "github"
    source_url: str
    url: str
    title: str
    repository: str
    release_id: int
    tag_name: str
    name: str | None = None
    body: str | None = None
    draft: bool = False
    prerelease: bool = False
    created_at: datetime | None = None
    published_at: datetime | None = None
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: OssMetadata = Field(default_factory=OssMetadata)


class GitHubCodeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["github"] = "github"
    source_url: str
    url: str
    title: str
    repository: str
    commit_sha: str
    path: str
    content: str
    size: int = 0
    blob_sha: str | None = None
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: OssMetadata = Field(default_factory=OssMetadata)


class OsvVulnerability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    url: str
    aliases: list[str] = Field(default_factory=list)
    summary: str | None = None
    published: datetime | None = None
    modified: datetime | None = None
    fixed_versions: list[str] = Field(default_factory=list)


class OsvMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vulnerability_count: int = 0
    truncated: bool = False


class OsvVulnerabilityResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["osv"] = "osv"
    source_url: str
    url: str
    package: str
    ecosystem: str
    version: str | None = None
    vulnerabilities: list[OsvVulnerability] = Field(default_factory=list)
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: OsvMetadata = Field(default_factory=OsvMetadata)


class DepsDevDependency(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    relation: str
    ecosystem: str


class DepsDevMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system: str
    dependency_count: int = 0
    dependencies_partial: bool = False


class DepsDevPackageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["deps.dev"] = "deps.dev"
    source_url: str
    url: str
    package: str
    ecosystem: str
    version: str
    published_at: datetime | None = None
    is_default: bool = False
    licenses: list[str] = Field(default_factory=list)
    dependencies: list[DepsDevDependency] = Field(default_factory=list)
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: DepsDevMetadata


OssResult = (
    OssRepositoryResult
    | GitHubReleaseResult
    | GitHubCodeResult
    | OsvVulnerabilityResult
    | DepsDevPackageResult
)


class SourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None


class OssSearchResponse(BaseModel):
    query: OssSearchQuery
    results: list[OssResult]
    sources: list[SourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> OssSearchResponse:
        """Flag every result with how it was served."""
        for result in self.results:
            result.cached = cached
            result.stale = stale
        return self
