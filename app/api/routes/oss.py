"""OSS retrieval routes."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_oss_service, require_token
from app.errors import ApiError, ErrorCode
from app.models.oss import DEPS_DEV_SYSTEMS, OssSearchResponse
from app.services.oss import OssService

REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{40}$")
SUPPORTED_PROVIDERS = frozenset({"github", "osv", "deps.dev"})
GITHUB_KINDS = frozenset({"repository", "releases", "code"})

router = APIRouter(tags=["oss"], dependencies=[Depends(require_token)])


@router.get("/v1/oss/search", response_model=OssSearchResponse, summary="Search OSS sources")
async def search_oss(
    service: Annotated[OssService, Depends(get_oss_service)],
    provider: Annotated[
        str,
        Query(description="Upstream provider: github, osv or deps.dev"),
    ] = "github",
    kind: Annotated[
        str,
        Query(
            min_length=1,
            max_length=20,
            description="GitHub resource kind: repository, releases or code",
        ),
    ] = "repository",
    repository: Annotated[
        str | None,
        Query(
            min_length=3,
            max_length=140,
            description="GitHub repository in owner/name form, e.g. fastapi/fastapi",
        ),
    ] = None,
    ecosystem: Annotated[
        str | None,
        Query(min_length=1, max_length=50, description="Package ecosystem, e.g. PyPI or PYPI"),
    ] = None,
    package: Annotated[
        str | None,
        Query(min_length=1, max_length=200, description="Package name, e.g. requests"),
    ] = None,
    version: Annotated[
        str | None,
        Query(min_length=1, max_length=100, description="Package version, e.g. 2.31.0"),
    ] = None,
    commit_sha: Annotated[
        str | None,
        Query(
            max_length=40,
            description="Full 40-character commit SHA for kind=code",
        ),
    ] = None,
    path: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=500,
            description="Repository-relative file path for kind=code",
        ),
    ] = None,
    limit: Annotated[
        int,
        Query(ge=1, le=30, description="Maximum releases to return for kind=releases"),
    ] = 10,
) -> OssSearchResponse:
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}; expected one of {supported}",
        )
    if kind not in GITHUB_KINDS:
        supported = ", ".join(sorted(GITHUB_KINDS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported kind: {kind}; expected one of {supported}",
        )
    if provider != "github" and kind != "repository":
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "kind is only supported for provider=github",
        )

    if provider == "github":
        repository = _require_param("repository", repository)
        if not REPOSITORY_PATTERN.fullmatch(repository):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "repository must be in owner/name form using letters, digits, '.', '_' or '-'",
            )
        if kind == "releases":
            return await service.search_releases(repository, limit)
        if kind == "code":
            commit_sha = _require_param("commit_sha", commit_sha)
            if not COMMIT_SHA_PATTERN.fullmatch(commit_sha):
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "commit_sha must be a full 40-character hexadecimal commit SHA",
                )
            file_path = _require_param("path", path).lstrip("/")
            if not file_path:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "path must point to a repository file",
                )
            return await service.search_code(repository, commit_sha, file_path)
        return await service.search_repository(repository)

    ecosystem = _require_param("ecosystem", ecosystem)
    package = _require_param("package", package)
    if provider == "osv":
        return await service.search_osv(ecosystem, package, version)

    version = _require_param("version", version)
    if ecosystem.strip().lower() not in DEPS_DEV_SYSTEMS:
        supported = ", ".join(sorted(DEPS_DEV_SYSTEMS.values()))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported deps.dev ecosystem: {ecosystem}; expected one of {supported}",
        )
    return await service.search_deps_dev(ecosystem, package, version)


def _require_param(name: str, value: str | None) -> str:
    normalised = value.strip() if isinstance(value, str) else ""
    if not normalised:
        raise ApiError(
            422,
            ErrorCode.INVALID_REQUEST,
            f"invalid request parameter: {name}",
        )
    return normalised
