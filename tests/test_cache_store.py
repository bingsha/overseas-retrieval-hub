"""SQLite 缓存存储测试：读写往返、TTL 过期判定与 upsert 覆盖。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.store.cache import CacheStore, ttl_seconds_for
from app.store.schema import SCHEMA_VERSION, init_db

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> CacheStore:
    db_path = tmp_path / "cache.db"
    init_db(db_path)
    return CacheStore(db_path)


def _write(
    store: CacheStore,
    key: str = "key-1",
    *,
    ttl: int | None = 600,
    payload: str = "{}",
) -> None:
    store.set(
        key,
        source="github",
        source_id="repo:fastapi/fastapi",
        source_url="https://github.com/fastapi/fastapi",
        payload=payload,
        ttl_seconds=ttl,
        now=NOW,
    )


def test_get_missing_key_returns_none(store: CacheStore) -> None:
    assert store.get("absent") is None


def test_set_and_get_roundtrip(store: CacheStore) -> None:
    _write(store, payload='{"results": []}')

    entry = store.get("key-1")

    assert entry is not None
    assert entry.payload == '{"results": []}'
    assert entry.source == "github"
    assert entry.source_id == "repo:fastapi/fastapi"
    assert entry.source_url == "https://github.com/fastapi/fastapi"
    assert entry.fetched_at == NOW
    assert entry.expires_at == NOW + timedelta(seconds=600)


def test_entry_expires_after_ttl(store: CacheStore) -> None:
    _write(store, ttl=60)

    entry = store.get("key-1")

    assert entry is not None
    assert entry.is_expired(NOW + timedelta(seconds=59)) is False
    assert entry.is_expired(NOW + timedelta(seconds=60)) is True


def test_permanent_entry_never_expires(store: CacheStore) -> None:
    _write(store, ttl=None)

    entry = store.get("key-1")

    assert entry is not None
    assert entry.expires_at is None
    assert entry.is_expired(NOW + timedelta(days=3650)) is False


def test_set_upserts_existing_key(store: CacheStore) -> None:
    _write(store, payload='{"version": 1}')
    later = NOW + timedelta(minutes=5)
    store.set(
        "key-1",
        source="github",
        source_id="repo:fastapi/fastapi",
        source_url="https://github.com/fastapi/fastapi",
        payload='{"version": 2}',
        ttl_seconds=60,
        now=later,
    )

    entry = store.get("key-1")

    assert entry is not None
    assert entry.payload == '{"version": 2}'
    assert entry.fetched_at == later
    assert entry.expires_at == later + timedelta(seconds=60)


def test_init_db_is_idempotent_and_preserves_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"

    init_db(db_path)
    store = CacheStore(db_path)
    store.set(
        "key-1",
        source="github",
        source_id="repo:a/b",
        source_url="https://github.com/a/b",
        payload="{}",
        ttl_seconds=60,
        now=NOW,
    )
    init_db(db_path)

    entry = store.get("key-1")
    assert entry is not None
    assert entry.payload == "{}"
    # schema 版本已落盘，重复启动不会重建表。
    with closing(sqlite3.connect(db_path)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert version == SCHEMA_VERSION


def test_ecommerce_namespace_ttl_expires_at_next_utc_midnight() -> None:
    # 当日缓存：12:00 UTC 写入，次日 00:00:01 UTC 过期。
    ttl = ttl_seconds_for("ecommerce:amazon_page", now=NOW)
    expires_at = NOW + timedelta(seconds=ttl)

    assert expires_at.date() == (NOW + timedelta(days=1)).date()


def test_listing_namespace_ttl_expires_at_next_utc_midnight() -> None:
    ttl = ttl_seconds_for("ecommerce:amazon_listing", now=NOW)
    expires_at = NOW + timedelta(seconds=ttl)

    assert expires_at.date() == (NOW + timedelta(days=1)).date()
    assert expires_at.time().hour == 0


def test_ecommerce_namespace_ttl_always_positive() -> None:
    # 23:59:59 UTC 写入时不允许出现 0 或负 TTL。
    late = datetime(2026, 12, 7, 23, 59, 59, tzinfo=UTC)
    ttl = ttl_seconds_for("ecommerce:amazon_page", now=late)

    assert ttl >= 60


def test_other_namespaces_keep_fixed_ttl() -> None:
    assert ttl_seconds_for("oss:github:repository") == 600
    assert ttl_seconds_for("scholar:openalex") == 86400
