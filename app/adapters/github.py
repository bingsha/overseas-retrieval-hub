"""GitHub REST adapter for repository, release and file retrieval."""

from __future__ import annotations

import base64
import binascii
from datetime import UTC, datetime
from typing import Any
from urllib.parse import SplitResult, quote, urljoin, urlsplit

import httpx
from pydantic import ValidationError

from app.errors import ApiError, ErrorCode
from app.http_client import get_with_retry
from app.models.oss import (
    GitHubCodeResult,
    GitHubReleaseResult,
    OssMetadata,
    OssRepositoryResult,
)

GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
REQUIRED_FIELDS = ("full_name", "html_url", "default_branch")
REDIRECT_STATUS = frozenset({301, 302})


class GitHubAdapter:
    """Translate GitHub REST lookups into the unified result models."""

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
        response = await self._get(f"{self._base_url}/repos/{full_name}")
        self._raise_for_status(response, full_name)
        payload = self._as_dict(self._decode_json(response))
        return self._to_result(payload, response.headers)

    async def get_releases(self, repository: str, limit: int = 10) -> list[GitHubReleaseResult]:
        url = f"{self._base_url}/repos/{repository}/releases?per_page={limit}"
        response = await self._get(url)
        self._raise_for_status(response, f"{repository} releases")
        payload = self._decode_json(response)
        if not isinstance(payload, list):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub releases response is not a JSON array",
            )
        return [self._to_release(raw, repository, response.headers) for raw in payload]

    async def get_file(
        self,
        repository: str,
        commit_sha: str,
        path: str,
    ) -> GitHubCodeResult:
        segments = path.split("/")
        if not path or any(segment in {"", ".", ".."} for segment in segments):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "GitHub file path must not contain empty or dot segments",
            )
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "GitHub file path must not contain control characters",
            )
        encoded_path = "/".join(quote(segment, safe="") for segment in segments)
        url = f"{self._base_url}/repos/{repository}/contents/{encoded_path}?ref={commit_sha}"
        response = await self._get(url)
        self._raise_for_status(response, f"{repository}:{path} at {commit_sha}")
        payload = self._decode_json(response)
        if isinstance(payload, list):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"GitHub path is a directory, not a file: {path}",
            )
        return self._to_file(self._as_dict(payload), repository, commit_sha, path, response.headers)

    async def _get(self, url: str) -> httpx.Response:
        response = await self._request(url)
        if response.status_code in REDIRECT_STATUS:
            response = await self._follow_redirect(response)
        return response

    async def _request(self, url: str) -> httpx.Response:
        headers = dict(GITHUB_HEADERS)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            return await get_with_retry(self._client, url, headers=headers)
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

    async def _follow_redirect(self, response: httpx.Response) -> httpx.Response:
        """Follow one same-origin redirect; GitHub 301 means the repo was renamed."""
        try:
            location = response.headers.get("location")
            if not location:
                raise ApiError(
                    502,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    f"GitHub API returned HTTP {response.status_code} without a Location header",
                    upstream_status=response.status_code,
                )
            target = urljoin(str(response.request.url), location)
            if not _same_origin(self._base_url, target):
                raise ApiError(
                    502,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "GitHub API redirected to an untrusted host",
                    upstream_status=response.status_code,
                )
        finally:
            await response.aclose()
        return await self._request(target)

    @staticmethod
    def _raise_for_status(response: httpx.Response, subject: str) -> None:
        status = response.status_code
        if status == 200:
            return
        if status in REDIRECT_STATUS:
            location = response.headers.get("location")
            detail = f" to {location}" if location else ""
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"GitHub API returned an unexpected redirect{detail}",
                upstream_status=status,
            )
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                f"GitHub resource not found: {subject}",
                upstream_status=status,
            )
        if status == 401:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "GitHub rejected the configured token",
                upstream_status=status,
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "GitHub API rate limit exceeded",
                upstream_status=status,
            )
        if status == 403:
            # secondary rate limit 常以 403 + Retry-After 出现，remaining 未必为 0。
            if response.headers.get("x-ratelimit-remaining") == "0" or response.headers.get(
                "retry-after"
            ):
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
    def _decode_json(response: httpx.Response) -> object:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub returned a non-JSON response",
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub returned invalid JSON",
            ) from exc

    @staticmethod
    def _as_dict(payload: object) -> dict[str, Any]:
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
                metadata=_metadata(headers),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub repository response failed schema validation",
            ) from exc

    @staticmethod
    def _to_release(
        raw: object,
        repository: str,
        headers: httpx.Headers,
    ) -> GitHubReleaseResult:
        if not isinstance(raw, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub releases response contains an unexpected entry",
            )
        missing = [
            name
            for name in ("tag_name", "html_url")
            if not isinstance(raw.get(name), str) or not raw[name]
        ]
        if not isinstance(raw.get("id"), int):
            missing.append("id")
        if missing:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                f"GitHub release response missing field: {', '.join(missing)}",
            )

        name = _optional_str(raw.get("name"))
        try:
            return GitHubReleaseResult(
                source="github",
                source_url=raw["html_url"],
                url=raw["html_url"],
                title=name or raw["tag_name"],
                repository=repository,
                release_id=raw["id"],
                tag_name=raw["tag_name"],
                name=name,
                body=_optional_str(raw.get("body")),
                draft=raw.get("draft") is True,
                prerelease=raw.get("prerelease") is True,
                created_at=raw.get("created_at"),
                published_at=raw.get("published_at"),
                fetched_at=datetime.now(UTC),
                metadata=_metadata(headers),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub release response failed schema validation",
            ) from exc

    @staticmethod
    def _to_file(
        payload: dict[str, Any],
        repository: str,
        commit_sha: str,
        path: str,
        headers: httpx.Headers,
    ) -> GitHubCodeResult:
        if payload.get("type") != "file":
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"GitHub path is not a file: {path}",
            )
        if payload.get("encoding") != "base64":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub file response missing field: encoding",
            )
        encoded_content = payload.get("content")
        if not isinstance(encoded_content, str):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub file response missing field: content",
            )
        try:
            raw_bytes = base64.b64decode(encoded_content)
        except (binascii.Error, ValueError) as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub file response contains invalid base64",
            ) from exc
        try:
            content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub file is not UTF-8 text",
            ) from exc

        permalink = f"https://github.com/{repository}/blob/{commit_sha}/{quote(path, safe='/')}"
        size = payload.get("size")
        try:
            return GitHubCodeResult(
                source="github",
                source_url=permalink,
                url=permalink,
                title=_optional_str(payload.get("name")) or path.rsplit("/", 1)[-1],
                repository=repository,
                commit_sha=commit_sha,
                path=path,
                content=content,
                size=size if isinstance(size, int) else len(raw_bytes),
                blob_sha=_optional_str(payload.get("sha")),
                fetched_at=datetime.now(UTC),
                metadata=_metadata(headers),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "GitHub file response failed schema validation",
            ) from exc


def _same_origin(base_url: str, target_url: str) -> bool:
    try:
        base = urlsplit(base_url)
        target = urlsplit(target_url)
        return (
            target.scheme == base.scheme
            and target.hostname == base.hostname
            and _port(target) == _port(base)
        )
    except ValueError:
        return False


def _port(url: SplitResult) -> int | None:
    return url.port or (443 if url.scheme == "https" else 80)


def _metadata(headers: httpx.Headers) -> OssMetadata:
    return OssMetadata(
        etag=headers.get("etag"),
        rate_limit_remaining=_int_or_none(headers.get("x-ratelimit-remaining")),
    )


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_default(value: object) -> int:
    return value if isinstance(value, int) else 0


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None
