"""OpenAlex adapter for scholarly works."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import ValidationError

from app.errors import ApiError, ErrorCode
from app.http_client import get_with_retry
from app.models.scholar import OpenAlexWorkResult, ScholarMetadata

OPENALEX_WORK_PREFIX = "https://openalex.org/"
DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)


class OpenAlexAdapter:
    """Translate an OpenAlex works search into unified scholarly results."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str = "https://api.openalex.org",
        mailto: str | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._mailto = mailto

    async def search(
        self,
        query: str,
        *,
        open_access_only: bool,
        limit: int,
    ) -> list[OpenAlexWorkResult]:
        params = {"search": query, "per-page": str(limit)}
        if open_access_only:
            params["filter"] = "is_oa:true"
        if self._mailto:
            params["mailto"] = self._mailto
        url = f"{self._base_url}/works?{urlencode(params)}"

        response = await self._get(url)
        self._raise_for_status(response)
        payload = self._decode_json(response)

        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex response missing field: results",
            )
        total_count = _int_or_none(_as_dict(payload.get("meta")).get("count"))
        results = [self._to_result(raw, total_count) for raw in raw_results]
        return _deduplicate(results)

    async def _get(self, url: str) -> httpx.Response:
        try:
            return await get_with_retry(
                self._client,
                url,
                headers={"Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "OpenAlex request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "OpenAlex request failed",
            ) from exc

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                "OpenAlex endpoint not found",
                upstream_status=status,
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "OpenAlex API rate limit exceeded",
                upstream_status=status,
            )
        if status in {400, 422}:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "OpenAlex rejected the search query",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"OpenAlex API returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex returned an unexpected JSON shape",
            )
        return payload

    @staticmethod
    def _to_result(raw: object, total_count: int | None) -> OpenAlexWorkResult:
        if not isinstance(raw, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex returned an unexpected work entry",
            )
        raw_id = raw.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex work response missing field: id",
            )
        title = _optional_str(raw.get("title")) or _optional_str(raw.get("display_name"))
        if title is None:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex work response missing field: title",
            )

        work_id = raw_id.removeprefix(OPENALEX_WORK_PREFIX)
        source_url = (
            raw_id
            if raw_id.lower().startswith(("http://", "https://"))
            else f"{OPENALEX_WORK_PREFIX}{work_id}"
        )
        landing_url = _http_url(_as_dict(raw.get("primary_location")).get("landing_page_url"))
        open_access = _as_dict(raw.get("open_access"))
        is_open_access = open_access.get("is_oa") is True

        try:
            return OpenAlexWorkResult(
                source="openalex",
                id=work_id,
                source_url=source_url,
                url=landing_url or source_url,
                title=title,
                doi=_normalise_doi(raw.get("doi")),
                publication_year=_int_or_none(raw.get("publication_year")),
                type=_optional_str(raw.get("type")),
                authors=_authors(raw.get("authorships")),
                is_open_access=is_open_access,
                oa_status=_optional_str(open_access.get("oa_status")),
                open_access_url=_open_access_url(raw, open_access, is_open_access),
                fetched_at=datetime.now(UTC),
                metadata=ScholarMetadata(total_count=total_count),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OpenAlex work failed schema validation",
            ) from exc


def _open_access_url(
    work: dict[str, Any],
    open_access: dict[str, Any],
    is_open_access: bool,
) -> str | None:
    """Only return http(s) URLs from records marked open access."""
    if not is_open_access:
        return None
    candidates = [open_access.get("oa_url")]
    best_location = _as_dict(work.get("best_oa_location"))
    candidates.extend([best_location.get("pdf_url"), best_location.get("landing_page_url")])
    for candidate in candidates:
        url = _http_url(candidate)
        if url is not None:
            return url
    return None


def _authors(authorships: object) -> list[str]:
    if not isinstance(authorships, list):
        return []
    names: list[str] = []
    for entry in authorships:
        author = _as_dict(_as_dict(entry).get("author"))
        name = _optional_str(author.get("display_name"))
        if name is not None:
            names.append(name)
    return names


def _deduplicate(results: list[OpenAlexWorkResult]) -> list[OpenAlexWorkResult]:
    seen: set[str] = set()
    unique: list[OpenAlexWorkResult] = []
    for result in results:
        key = f"doi:{result.doi}" if result.doi else f"id:{result.id}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(result)
    return unique


def _normalise_doi(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    doi = value.strip()
    lowered = doi.lower()
    for prefix in DOI_PREFIXES:
        if lowered.startswith(prefix):
            doi = doi[len(prefix) :]
            break
    doi = doi.strip().lower()
    return doi or None


def _http_url(value: object) -> str | None:
    if isinstance(value, str) and value.lower().startswith(("http://", "https://")):
        return value
    return None


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None
