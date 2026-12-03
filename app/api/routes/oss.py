"""OSS retrieval routes."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_oss_service, require_token
from app.errors import ApiError, ErrorCode
from app.models.oss import OssSearchResponse
from app.services.oss import OssService

REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

router = APIRouter(tags=["oss"], dependencies=[Depends(require_token)])


@router.get("/v1/oss/search", response_model=OssSearchResponse, summary="Search OSS repositories")
async def search_oss(
    repository: Annotated[
        str,
        Query(
            min_length=3,
            max_length=140,
            description="Repository in owner/name form, e.g. fastapi/fastapi",
        ),
    ],
    service: Annotated[OssService, Depends(get_oss_service)],
    provider: Annotated[str, Query(description="Upstream provider")] = "github",
) -> OssSearchResponse:
    if provider != "github":
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"unsupported provider: {provider}",
        )
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "repository must be in owner/name form using letters, digits, '.', '_' or '-'",
        )
    return await service.search_repository(repository)
