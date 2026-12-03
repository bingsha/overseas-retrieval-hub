"""Shared route dependencies."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Header, Request

from app.config import Settings
from app.errors import ApiError, ErrorCode
from app.services.oss import OssService, build_oss_service
from app.services.scholar import ScholarService, build_scholar_service


def get_settings(request: Request) -> Settings:
    """Return the settings bound to the running application."""
    return request.app.state.settings


def get_oss_service(request: Request) -> OssService:
    return build_oss_service(request.app.state.http_client, get_settings(request))


def get_scholar_service(request: Request) -> ScholarService:
    return build_scholar_service(request.app.state.http_client, get_settings(request))


def require_query_param(name: str, value: str | None) -> str:
    """Return a trimmed required query value or raise the unified 422 error."""
    normalised = value.strip() if isinstance(value, str) else ""
    if not normalised:
        raise ApiError(
            422,
            ErrorCode.INVALID_REQUEST,
            f"invalid request parameter: {name}",
        )
    return normalised


async def require_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Require a bearer token that matches ``RETRIEVAL_API_TOKEN``.

    An unset server token fails closed instead of accepting any credential.
    """
    expected = get_settings(request).api_token.get_secret_value()
    if not expected:
        raise ApiError(
            503,
            ErrorCode.SERVER_MISCONFIGURED,
            "RETRIEVAL_API_TOKEN is not configured on the server",
        )

    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(token, expected):
        raise ApiError(
            401,
            ErrorCode.UNAUTHORIZED,
            "missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
