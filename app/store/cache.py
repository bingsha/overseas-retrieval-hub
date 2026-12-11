"""TTL response cache backed by SQLite.

Every stored row carries ``source_id``, ``source_url`` and ``fetched_at`` so
callers can always trace cached payloads back to their origin.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from app.store.schema import connect

if TYPE_CHECKING:
    from pathlib import Path

# 按数据特性的分级 TTL；None 表示内容不可变、可长期保存。
# ecommerce:amazon_page 的 TTL 动态计算（当日缓存），在 ttl_seconds_for 中特判。
CACHE_TTL_SECONDS: dict[str, int | None] = {
    "oss:github:repository": 600,
    "oss:github:releases": 300,
    "oss:github:code": None,
    "oss:osv": 3600,
    "oss:deps.dev": 3600,
    "scholar:openalex": 86400,
    "web:searxng": 21600,
    "web:deepseek": 21600,
    "web:auto": 21600,
    "web:fetch": 86400,
}
DEFAULT_CACHE_TTL_SECONDS = 600
# 当日缓存 namespace：TTL 到下一个 UTC 零点。
DAILY_TTL_NAMESPACES = frozenset({"ecommerce:amazon_page", "ecommerce:amazon_listing"})
DAILY_TTL_MINIMUM_SECONDS = 60


def ttl_seconds_for(namespace: str, *, now: datetime | None = None) -> int | None:
    """Return the configured TTL for a cache namespace."""
    if namespace in DAILY_TTL_NAMESPACES:
        return _seconds_to_next_utc_midnight(now or datetime.now(UTC))
    return CACHE_TTL_SECONDS.get(namespace, DEFAULT_CACHE_TTL_SECONDS)


def _seconds_to_next_utc_midnight(now: datetime) -> int:
    """Seconds until the next UTC midnight, floored at a small positive value."""
    current = now.astimezone(UTC)
    next_day = current + timedelta(days=1)
    next_midnight = datetime(next_day.year, next_day.month, next_day.day, tzinfo=UTC)
    return max(DAILY_TTL_MINIMUM_SECONDS, int((next_midnight - current).total_seconds()) + 1)


@dataclass(frozen=True)
class CacheEntry:
    payload: str
    source: str
    source_id: str
    source_url: str
    fetched_at: datetime
    expires_at: datetime | None

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        return self.expires_at <= (now or datetime.now(UTC))


class CacheStore:
    """Small key/value store; connections open per operation."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def get(self, cache_key: str) -> CacheEntry | None:
        with connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT payload, source, source_id, source_url, fetched_at, expires_at "
                "FROM cache_entries WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        return CacheEntry(
            payload=row["payload"],
            source=row["source"],
            source_id=row["source_id"],
            source_url=row["source_url"],
            fetched_at=_parse_datetime(row["fetched_at"]),
            expires_at=_parse_datetime(row["expires_at"]) if row["expires_at"] else None,
        )

    def set(
        self,
        cache_key: str,
        *,
        source: str,
        source_id: str,
        source_url: str,
        payload: str,
        ttl_seconds: int | None,
        now: datetime | None = None,
    ) -> None:
        written_at = now or datetime.now(UTC)
        expires_at = None if ttl_seconds is None else written_at + timedelta(seconds=ttl_seconds)
        with connect(self._db_path) as conn:
            conn.execute(
                "INSERT INTO cache_entries "
                "(cache_key, source, source_id, source_url, payload, fetched_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET "
                "source = excluded.source, "
                "source_id = excluded.source_id, "
                "source_url = excluded.source_url, "
                "payload = excluded.payload, "
                "fetched_at = excluded.fetched_at, "
                "expires_at = excluded.expires_at",
                (
                    cache_key,
                    source,
                    source_id,
                    source_url,
                    payload,
                    _format_datetime(written_at),
                    _format_datetime(expires_at) if expires_at else None,
                ),
            )

    def delete(self, cache_key: str) -> None:
        with connect(self._db_path) as conn:
            conn.execute("DELETE FROM cache_entries WHERE cache_key = ?", (cache_key,))

    def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete expired rows; permanent entries (``expires_at IS NULL``) survive."""
        timestamp = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM cache_entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (_format_datetime(timestamp),),
            )
            return cursor.rowcount


def _format_datetime(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)
