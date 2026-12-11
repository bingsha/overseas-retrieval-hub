"""Shared cache orchestration for service-layer reads.

Semantics required by ``app/AGENTS.md``:

- fresh hit: return cached payload flagged ``cached=true``;
- expired entry + transient upstream failure: return old payload flagged
  ``cached=true`` and ``stale=true``;
- any other upstream error: propagate, never mask a real 404 behind old data.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from app.errors import ApiError, ErrorCode
from app.store.cache import ttl_seconds_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from app.store.cache import CacheStore

logger = logging.getLogger("app.cache")

TRANSIENT_ERROR_CODES = frozenset({ErrorCode.UPSTREAM_RATE_LIMITED, ErrorCode.UPSTREAM_UNAVAILABLE})


def make_cache_key(namespace: str, **params: object) -> str:
    """Deterministic key from a namespace and already-normalised parameters."""
    canonical = json.dumps(
        {"namespace": namespace, "params": params},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def serve_cached[T: BaseModel](
    cache: CacheStore | None,
    *,
    namespace: str,
    cache_key: str,
    parse: Callable[[str], T],
    fetch: Callable[[], Awaitable[T]],
    source: str,
    source_id: str,
    source_url: str,
    cacheable: Callable[[T], bool] | None = None,
) -> T:
    """Serve a response model through the TTL cache with stale fallback.

    ``cacheable`` 为 None 时维持旧行为（全部写入）；传入谓词后，判定为
    不可缓存的响应（如空结果、降级结果）只返回、不写缓存。
    """
    entry = None
    if cache is not None:
        try:
            entry = await asyncio.to_thread(cache.get, cache_key)
        except sqlite3.Error:
            logger.warning("cache read failed", exc_info=True)

    if entry is not None and not entry.is_expired():
        parsed = _try_parse(parse, entry.payload)
        if parsed is not None:
            return parsed.mark_cached(cached=True)

    try:
        response = await fetch()
    except ApiError as exc:
        if entry is not None and entry.is_expired() and exc.code in TRANSIENT_ERROR_CODES:
            parsed = _try_parse(parse, entry.payload)
            if parsed is not None:
                logger.info("serving stale cache entry", extra={"source": source})
                stale_response = parsed.mark_cached(cached=True, stale=True)
                stale_response.degraded = True
                for source_status in stale_response.sources:
                    if source_status.name == source:
                        source_status.status = "failed"
                        source_status.error = "stale cache served after upstream failure"
                return stale_response
        raise

    if cache is not None and (cacheable is None or cacheable(response)):
        try:
            await asyncio.to_thread(
                cache.set,
                cache_key,
                source=source,
                source_id=source_id,
                source_url=source_url,
                payload=response.model_dump_json(),
                ttl_seconds=ttl_seconds_for(namespace),
            )
        except sqlite3.Error:
            logger.warning("cache write failed", exc_info=True)

    return response.mark_cached(cached=False)


def _try_parse[T: BaseModel](parse: Callable[[str], T], payload: str) -> T | None:
    try:
        return parse(payload)
    except ValidationError:
        logger.warning("cache payload failed validation; treating as a miss")
        return None
