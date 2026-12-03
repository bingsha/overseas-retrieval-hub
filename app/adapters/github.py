"""GitHub REST adapter for repository metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError

from app.errors import ApiError, ErrorCode
from app.http_client import get_with_retry
from app.models.oss import OssMetadata, OssRepositoryResult

GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
REQUIRED_FIELDS = ("full_name", "html_url", "default_branch")


class GitHubAdapter:
    """Translate a GitHub repository lookup into the unified result model."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str = "https://api.github.com",
        token: str | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._token = token

    async def get_repository(self, full_name: str) -> OssRepositoryResult:
        headers = dict(GITHUB_HEADERS)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        url = f"{self._base_url}/repos/{full_name}"
        try:
            response = await get_with_retry(self._client, url, headers=headers)
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "GitHub request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "GitHub request failed",
            ) from exc

        self._raise_for_status(response, full_name)
        payload = self._decode_json(response)
        return self._to_result(payload, response.headers)

    @staticmethod
    def _raise_for_status(response: httpx.Response, full_name: str) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                f"GitHub repository not found: {full_name}",
                upstream_status=status,
            )
        if status in {403, 429}:
            if response.headers.get("x-ratelimit-remaining") == "0":
                raise ApiError(
                    503,
                    ErrorCode.UPSTREAM_RATE_LIMITED,
                    "GitHub API rate limit exceeded",
                    upstream_status=status,
                )
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "GitHub API rejected the request",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"GitHub API returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub returned an unexpected JSON shape",
            )
        return payload

    @staticmethod
    def _to_result(payload: dict[str, Any], headers: httpx.Headers) -> OssRepositoryResult:
        missing = [
            name
            for name in REQUIRED_FIELDS
            if not isinstance(payload.get(name), str) or not payload[name]
        ]
        if missing:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                f"GitHub repository response missing field: {', '.join(missing)}",
            )

        license_data = payload.get("license")
        license_spdx = license_data.get("spdx_id") if isinstance(license_data, dict) else None
        raw_topics = payload.get("topics")
        topics = (
            [topic for topic in raw_topics if isinstance(topic, str)]
            if isinstance(raw_topics, list)
            else []
        )

        try:
            return OssRepositoryResult(
                source="github",
                source_url=payload["html_url"],
                url=payload["html_url"],
                title=payload["full_name"],
                full_name=payload["full_name"],
                default_branch=payload["default_branch"],
                description=_optional_str(payload.get("description")),
                stars=_int_or_default(payload.get("stargazers_count")),
                forks=_int_or_default(payload.get("forks_count")),
                open_issues=_int_or_default(payload.get("open_issues_count")),
                language=_optional_str(payload.get("language")),
                license_spdx=_optional_str(license_spdx),
                topics=topics,
                archived=payload.get("archived") is True,
                created_at=payload.get("created_at"),
                updated_at=payload.get("updated_at"),
                pushed_at=payload.get("pushed_at"),
                fetched_at=datetime.now(UTC),
                metadata=OssMetadata(
                    etag=headers.get("etag"),
                    rate_limit_remaining=_int_or_none(headers.get("x-ratelimit-remaining")),
                ),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub repository response failed schema validation",
            ) from exc


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_default(value: object) -> int:
    return value if isinstance(value, int) else 0


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None
