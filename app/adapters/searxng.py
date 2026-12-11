"""SearXNG adapter for general web discovery."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from app.adapters.web_utils import (
    optional_float,
    optional_str,
    parse_datetime,
    require_http_url,
    require_list,
    require_str,
)
from app.errors import ApiError, ErrorCode
from app.http_client import get_with_retry
from app.models.web import WebResultMetadata, WebSearchResult

SOURCE = "searxng"
MAX_UNRESPONSIVE_ENTRIES = 10
MAX_UNRESPONSIVE_MESSAGE_CHARS = 200

logger = logging.getLogger("app.adapters.searxng")


@dataclass(frozen=True)
class SearxngSearchPage:
    """上游响应的完整信号：结果与引擎不可用说明分开交付。"""

    results: list[WebSearchResult]
    unresponsive_engines: list[str]


class SearxngAdapter:
    def __init__(self, client: httpx.AsyncClient, *, base_url: str | None) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/") if base_url else None

    async def search(
        self,
        query: str,
        *,
        language: str | None,
        limit: int,
    ) -> list[WebSearchResult]:
        if not self._base_url:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "SEARXNG_BASE_URL is not configured on the server",
            )

        params = {
            "q": query,
            "format": "json",
            "categories": "general",
            "safesearch": "1",
            "pageno": "1",
        }
        if language:
            params["language"] = language
        url = f"{self._base_url}/search?{urlencode(params)}"

        try:
            response = await get_with_retry(
                self._client,
                url,
                headers={"Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "SearXNG request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "SearXNG request failed",
            ) from exc

        self._raise_for_status(response)
        payload = self._decode_json(response)
        raw_results = require_list(payload, source=SOURCE)
        unresponsive = _parse_unresponsive_engines(payload)

        fetched_at = datetime.now(UTC)
        results = [self._to_result(raw, fetched_at=fetched_at) for raw in raw_results]
        return SearxngSearchPage(results=results[:limit], unresponsive_engines=unresponsive)

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 404:
            raise ApiError(
                404, ErrorCode.NOT_FOUND, "SearXNG endpoint not found", upstream_status=status
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "SearXNG rate limit exceeded",
                upstream_status=status,
            )
        if status in {401, 403}:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "SearXNG rejected the request; JSON output may be disabled",
                upstream_status=status,
            )
        if status in {400, 422}:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "SearXNG rejected the search query",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"SearXNG returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "SearXNG returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(502, ErrorCode.PARSE_FAILED, "SearXNG returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ApiError(502, ErrorCode.PARSE_FAILED, "SearXNG returned an unexpected JSON shape")
        return payload

    @staticmethod
    def _to_result(raw: object, *, fetched_at: datetime) -> WebSearchResult:
        if not isinstance(raw, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "SearXNG returned an unexpected result entry",
            )
        title = require_str(raw, "title", source=SOURCE)
        url = require_http_url(require_str(raw, "url", source=SOURCE), field="url", source=SOURCE)
        engines = raw.get("engines")
        return WebSearchResult(
            source=SOURCE,
            title=title,
            url=url,
            snippet=optional_str(raw.get("content")),
            summary=None,
            published_at=parse_datetime(raw.get("publishedDate")),
            source_url=url,
            fetched_at=fetched_at,
            metadata=WebResultMetadata(
                engine=optional_str(raw.get("engine")),
                engines=[item for item in engines if isinstance(item, str)]
                if isinstance(engines, list)
                else [],
                score=optional_float(raw.get("score")),
                authority=None,
                rerank_score=None,
                site_name=None,
            ),
        )


def _parse_unresponsive_engines(payload: dict[str, Any]) -> list[str]:
    """解析引擎不可用说明；契约变化（非数组）直接报错，不猜默认值。"""
    raw = payload.get("unresponsive_engines")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "SearXNG returned an unexpected unresponsive_engines field",
        )
    entries: list[str] = []
    for item in raw:
        if len(entries) >= MAX_UNRESPONSIVE_ENTRIES:
            break
        if isinstance(item, str):
            engine, message = item, ""
        elif isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
            engine = item[0]
            message = item[1] if len(item) > 1 and isinstance(item[1], str) else ""
        else:
            logger.warning("skipping malformed unresponsive_engines entry")
            continue
        text = f"{engine}: {message}" if message else engine
        entries.append(text[:MAX_UNRESPONSIVE_MESSAGE_CHARS])
    return entries
