"""Shared outbound HTTP client construction."""

from __future__ import annotations

import httpx

from app import __version__
from app.config import Settings


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """Create the single process-wide async client used for upstream calls."""
    concurrency = settings.fetch_concurrency
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds),
        limits=httpx.Limits(
            max_connections=concurrency,
            max_keepalive_connections=concurrency,
        ),
        follow_redirects=False,
        headers={"User-Agent": f"overseas-retrieval-hub/{__version__}"},
    )
