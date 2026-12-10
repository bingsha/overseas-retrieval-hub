"""受控网页抓取：SSRF 校验、robots、大小限制、正文提取与质量判定。

Run B 的教训（``docs/baseline-2026-12-10.md`` 第 8.5 节）：``200`` 不等于成功。
反爬页、JS 校验页和导航壳必须显式失败，不能作为正文返回。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx

from app.adapters.amazon_page import RobotsCache
from app.adapters.html_extract import extract_html_page, looks_like_block_page
from app.errors import ApiError, ErrorCode
from app.http_client import MAX_RETRIES, RETRYABLE_STATUS, _backoff
from app.models.web import FetchResponse, WebSourceStatus
from app.url_guard import PinnedTarget, resolve_public_target, validate_fetch_url

logger = logging.getLogger("app.adapters.web_fetch")

MAX_REDIRECTS = 3
REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_CONTENT_TYPES = frozenset({"text/plain"})
FETCH_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
ACCEPT_HEADER = "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1"


@dataclass(frozen=True)
class RawPage:
    status: int
    content_type: str | None
    charset: str | None
    body: bytes
    truncated: bool
    location: str | None


class WebFetchAdapter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        max_bytes: int,
        max_text_chars: int,
        min_text_chars: int,
        robots_cache: RobotsCache | None = None,
    ) -> None:
        self._client = client
        self._max_bytes = max_bytes
        self._max_text_chars = max_text_chars
        self._min_text_chars = min_text_chars
        self._robots_cache = robots_cache if robots_cache is not None else RobotsCache()

    async def fetch(self, url: str) -> FetchResponse:
        original = validate_fetch_url(url)
        current = original
        for _ in range(MAX_REDIRECTS + 1):
            target = await resolve_public_target(current)
            await self._ensure_robots(target, current)
            page = await self._request(target)
            if page.status in REDIRECT_STATUS:
                current = self._redirect_target(current, page.location)
                continue
            return self._build_response(original, current, page)
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"too many redirects (limit {MAX_REDIRECTS})",
        )

    async def _request(self, target: PinnedTarget) -> RawPage:
        headers = {
            "Host": target.host_header(),
            "User-Agent": FETCH_USER_AGENT,
            "Accept": ACCEPT_HEADER,
        }
        extensions: dict[str, Any] = {"sni_hostname": target.host}
        for attempt in range(MAX_RETRIES + 1):
            try:
                async with self._client.stream(
                    "GET",
                    target.url,
                    headers=headers,
                    extensions=extensions,
                ) as response:
                    if response.status_code in RETRYABLE_STATUS and attempt < MAX_RETRIES:
                        await response.aclose()
                        await _backoff(attempt)
                        continue
                    if response.status_code in REDIRECT_STATUS:
                        return RawPage(
                            status=response.status_code,
                            content_type=None,
                            charset=None,
                            body=b"",
                            truncated=False,
                            location=response.headers.get("location"),
                        )
                    if response.status_code != 200:
                        self._raise_for_status(response.status_code)
                    body, truncated = await self._read_limited(response)
                    content_type = _content_type(response.headers.get("content-type"))
                    return RawPage(
                        status=response.status_code,
                        content_type=content_type,
                        charset=response.charset_encoding,
                        body=body,
                        truncated=truncated,
                        location=None,
                    )
            except httpx.TimeoutException as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        504,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "target page request timed out",
                    ) from exc
            except httpx.TransportError as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        502,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "target page request failed",
                    ) from exc
            await _backoff(attempt)
        raise RuntimeError("retry loop exhausted without returning a response")

    async def _read_limited(self, response: httpx.Response) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            remaining = self._max_bytes - total
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                return b"".join(chunks), True
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks), False

    async def _ensure_robots(self, target: PinnedTarget, logical_url: str) -> None:
        origin = f"{target.scheme}://{target.host_header()}"
        parser = self._robots_cache.get(origin)
        if parser is None:
            parser = await self._load_robots(origin)
            if parser is not None:
                self._robots_cache.set(origin, parser)
        if parser is not None and not parser.can_fetch(FETCH_USER_AGENT, logical_url):
            logger.warning("robots.txt disallows fetch", extra={"host": target.host})
            raise ApiError(
                503,
                ErrorCode.ROBOTS_BLOCKED,
                "robots.txt disallows fetching this URL",
            )

    async def _load_robots(self, origin: str) -> RobotFileParser | None:
        """robots.txt 不可达时 fail-open 并告警，与电商适配器保持一致。"""
        try:
            pinned = await resolve_public_target(f"{origin}/robots.txt")
            async with self._client.stream(
                "GET",
                pinned.url,
                headers={
                    "Host": pinned.host_header(),
                    "User-Agent": FETCH_USER_AGENT,
                },
                extensions={"sni_hostname": pinned.host},
            ) as response:
                response.raise_for_status()
                body, _ = await self._read_limited(response)
                text = _decode(body, response.charset_encoding)
        except (httpx.HTTPError, ApiError) as exc:
            logger.warning("robots.txt fetch failed; proceeding fail-open", exc_info=exc)
            return None

        parser = RobotFileParser()
        parser.parse(text.splitlines())
        return parser

    def _build_response(self, original: str, final_url: str, page: RawPage) -> FetchResponse:
        if page.content_type and page.content_type not in (HTML_CONTENT_TYPES | TEXT_CONTENT_TYPES):
            raise ApiError(
                415,
                ErrorCode.UNSUPPORTED_CONTENT,
                f"unsupported content type: {page.content_type}",
            )

        body_text = _decode(page.body, page.charset)
        truncated = page.truncated
        title: str | None = None
        description: str | None = None
        canonical_url: str | None = None
        published_at: datetime | None = None

        if page.content_type in TEXT_CONTENT_TYPES:
            text = body_text.strip()
            if len(text) > self._max_text_chars:
                text = text[: self._max_text_chars].rstrip()
                truncated = True
        else:
            extracted = extract_html_page(
                body_text,
                base_url=final_url,
                max_text_chars=self._max_text_chars,
            )
            if looks_like_block_page(body_text, extracted.text):
                raise ApiError(
                    503,
                    ErrorCode.ACCESS_BLOCKED,
                    "target page appears to be an anti-bot or JavaScript interstitial",
                )
            text = extracted.text
            title = extracted.title
            description = extracted.description
            canonical_url = extracted.canonical_url
            published_at = extracted.published_at
            truncated = truncated or extracted.text_truncated

        if len(text) < self._min_text_chars:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "target page has no extractable body text",
            )

        return FetchResponse(
            url=original,
            final_url=final_url,
            status=page.status,
            title=title,
            text=text,
            text_chars=len(text),
            content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            content_type=page.content_type,
            canonical_url=canonical_url,
            description=description,
            published_at=published_at,
            truncated=truncated,
            source_url=final_url,
            fetched_at=datetime.now(UTC),
            sources=[WebSourceStatus(name="http", status="ok")],
        )

    @staticmethod
    def _redirect_target(current: str, location: str | None) -> str:
        if not location:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "redirect response missing Location header",
            )
        return validate_fetch_url(urljoin(current, location))

    @staticmethod
    def _raise_for_status(status: int) -> None:
        if status in {401, 403, 451}:
            raise ApiError(
                503,
                ErrorCode.ACCESS_BLOCKED,
                "target page refused access",
                upstream_status=status,
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "target page rate limited the request",
                upstream_status=status,
            )
        if status in {404, 410}:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                "target page not found",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"target page returned HTTP {status}",
            upstream_status=status,
        )


def _content_type(value: str | None) -> str | None:
    if not value:
        return None
    return value.split(";")[0].strip().lower() or None


def _decode(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")
