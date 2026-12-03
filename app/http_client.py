"""Shared outbound HTTP client and retry policy."""

from __future__ import annotations

import asyncio
import secrets

import httpx

from app import __version__
from app.config import Settings

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 2


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """Create the single process-wide async client used for upstream calls."""
    concurrency = settings.fetch_concurrency
    total = settings.http_timeout_seconds
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            connect=min(3.0, total),
            read=total,
            write=total,
            pool=total,
        ),
        limits=httpx.Limits(
            max_connections=concurrency,
            max_keepalive_connections=concurrency,
        ),
        follow_redirects=False,
        headers={"User-Agent": f"overseas-retrieval-hub/{__version__}"},
    )


async def _backoff(attempt: int) -> None:
    """Exponential backoff with small jitter, capped by the retry count."""
    delay = 0.2 * (2**attempt) + secrets.randbelow(100) / 1000
    await asyncio.sleep(delay)


async def get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_retries: int = MAX_RETRIES,
) -> httpx.Response:
    """GET with retries limited to idempotent transient failures."""
    for attempt in range(max_retries + 1):
        try:
            response = await client.get(url, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt >= max_retries:
                raise
        else:
            if response.status_code not in RETRYABLE_STATUS or attempt >= max_retries:
                return response
            await response.aclose()
        await _backoff(attempt)
    raise RuntimeError("retry loop exhausted without returning a response")
