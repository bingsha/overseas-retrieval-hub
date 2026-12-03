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
SUPPORTED_PROVIDERS = frozenset({"github", "osv", "deps.dev"})

router = APIRouter(tags=["oss"], dependencies=[Depends(require_token)])


@router.get("/v1/oss/search", response_model=OssSearchResponse, summary="Search OSS sources")
async def search_oss(
    service: Annotated[OssService, Depends(get_oss_service)],
    provider: Annotated[
        str,
        Query(description="Upstream provider: github, osv or deps.dev"),
    ] = "github",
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
) -> OssSearchResponse:
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}; expected one of {supported}",
        )

    if provider == "github":
        repository = _require_param("repository", repository)
        if not REPOSITORY_PATTERN.fullmatch(repository):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "repository must be in owner/name form using letters, digits, '.', '_' or '-'",
            )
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
