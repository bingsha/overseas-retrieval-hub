"""DeepSeek Search API adapter (managed discovery layer).

契约来源：``https://api-docs.deepseek.com/api/search/``。实测结论：这层只适合发现，不承诺结构化真值。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.adapters.web_utils import (
    optional_float,
    optional_int,
    optional_str,
    parse_datetime,
    require_http_url,
    require_list,
    require_str,
)
from app.errors import ApiError, ErrorCode
from app.http_client import MAX_RETRIES, RETRYABLE_STATUS, _backoff
from app.models.web import WebResultMetadata, WebSearchResult

SOURCE = "deepseek"
MAX_QUERY_CHARS = 128


@dataclass(frozen=True)
class DeepseekSearchPage:
    """上游响应的完整信号：结果与语言算子生效状态分开交付。"""

    results: list[WebSearchResult]
    language_applied: bool | None


class DeepseekSearchAdapter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        api_key: str,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    @property
    def configured(self) -> bool:
        """供编排层判断兜底是否可用，不暴露密钥本身。"""
        return bool(self._api_key)

    async def search(
        self,
        query: str,
        *,
        language: str | None,
        limit: int,
        question: str | None = None,
    ) -> DeepseekSearchPage:
        if not self._api_key:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "DEEPSEEK_API_KEY is not configured on the server",
            )

        final_query, language_applied = _with_language(query, language)
        payload: dict[str, object] = {
            "query": final_query,
            "count": limit,
            "need_content": False,
        }
        if question:
            payload["ori_question"] = question
        url = f"{self._base_url}/v1/tools/search"
        response = await self._post(url, payload)

        self._raise_for_status(response)
        body = self._decode_json(response)
        raw_results = require_list(body, source="DeepSeek Search")

        fetched_at = datetime.now(UTC)
        results = [self._to_result(raw, fetched_at=fetched_at) for raw in raw_results]
        return DeepseekSearchPage(results=results[:limit], language_applied=language_applied)

    async def _post(self, url: str, payload: dict[str, object]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = await self._client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        504,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "DeepSeek Search request timed out",
                    ) from exc
            except httpx.TransportError as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        502,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "DeepSeek Search request failed",
                    ) from exc
            else:
                if response.status_code not in RETRYABLE_STATUS or attempt >= MAX_RETRIES:
                    return response
                await response.aclose()
            await _backoff(attempt)
        raise RuntimeError("retry loop exhausted without returning a response")

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                "DeepSeek Search endpoint not found",
                upstream_status=status,
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "DeepSeek Search rate limit exceeded",
                upstream_status=status,
            )
        if status in {401, 402}:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "DeepSeek Search credential or balance is invalid",
                upstream_status=status,
            )
        if status == 403:
            raise ApiError(
                503,
                ErrorCode.ACCESS_BLOCKED,
                "DeepSeek Search rejected the request",
                upstream_status=status,
            )
        if status in {408, 504}:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"DeepSeek Search returned HTTP {status}",
                upstream_status=status,
            )
        if status in {400, 413, 422}:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "DeepSeek Search rejected the search query",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"DeepSeek Search returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, object]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "DeepSeek Search returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "DeepSeek Search returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "DeepSeek Search returned an unexpected JSON shape",
            )
        return payload

    @staticmethod
    def _to_result(raw: object, *, fetched_at: datetime) -> WebSearchResult:
        if not isinstance(raw, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "DeepSeek Search returned an unexpected result entry",
            )
        title = require_str(raw, "title", source="DeepSeek Search")
        url = require_http_url(
            require_str(raw, "url", source="DeepSeek Search"),
            field="url",
            source="DeepSeek Search",
        )
        authority = optional_int(raw.get("authority"))
        return WebSearchResult(
            source=SOURCE,
            title=title,
            url=url,
            snippet=optional_str(raw.get("snippet")),
            summary=optional_str(raw.get("summary")),
            published_at=parse_datetime(raw.get("date")),
            source_url=url,
            fetched_at=fetched_at,
            metadata=WebResultMetadata(
                engine=None,
                engines=[],
                score=None,
                authority=None if authority == -1 else authority,
                rerank_score=optional_float(raw.get("rerank_score")),
                site_name=optional_str(raw.get("site_name")),
            ),
        )


def _with_language(query: str, language: str | None) -> tuple[str, bool | None]:
    """DeepSeek 用 ``lang:`` 算子表达语言；只取主语言码，超长时不加也不截断。

    返回 ``(最终查询, 是否生效)``：未传 language 为 ``None``，正常附加为 ``True``，
    因 128 字符上限被省略为 ``False``，供调用方回显 ``language_applied``。
    """
    if not language:
        return query, None
    primary = language.split("-", 1)[0]
    suffix = f" lang:{primary}"
    if len(query) + len(suffix) <= MAX_QUERY_CHARS:
        return f"{query}{suffix}", True
    return query, False
