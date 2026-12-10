"""快照与告警存储测试：落库往返、上一快照、90 天清理与告警去重。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.models.ecommerce import EcommerceSnapshot
from app.store.ecommerce_snapshots import SnapshotStore
from app.store.schema import SCHEMA_VERSION, init_db

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
ASIN = "B0EXAMPLE1"


def snapshot(
    *,
    asin: str = ASIN,
    page_price: float | None = 29.99,
    promo_type: str = "none",
    promo_text: str | None = None,
    availability: str = "unknown",
    fetched_at: datetime = NOW,
) -> EcommerceSnapshot:
    return EcommerceSnapshot(
        asin=asin,
        title="Example Widget",
        list_price=39.99,
        page_price=page_price,
        currency="USD",
        package_count=1,
        promo_type=promo_type,
        promo_text=promo_text,
        estimated_final_price=None,
        availability=availability,
        field_status={"page_price": "ok"},
        captured_at=fetched_at,
        fetched_at=fetched_at,
        source_url=f"https://www.amazon.com/dp/{asin}",
    )


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    db_path = tmp_path / "retrieval.db"
    init_db(db_path)
    return SnapshotStore(db_path)


def test_schema_upgrades_v1_database(tmp_path: Path) -> None:
    """v1 库升级到 v2：旧表数据保留，新表可用。"""
    db_path = tmp_path / "retrieval.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            "CREATE TABLE cache_entries (cache_key TEXT PRIMARY KEY, source TEXT NOT NULL, "
            "source_id TEXT NOT NULL, source_url TEXT NOT NULL, payload TEXT NOT NULL, "
            "fetched_at TEXT NOT NULL, expires_at TEXT);"
            "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, job_type TEXT NOT NULL, "
            "idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, "
            "source_url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', "
            "attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, "
            "lease_owner TEXT, lease_expires_at TEXT, result TEXT, last_error TEXT, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT);"
            "INSERT INTO cache_entries VALUES "
            "('k', 'github', 'repo:a/b', 'https://github.com/a/b', '{}', '2026-12-01', NULL);"
            "PRAGMA user_version = 1;"
        )

    init_db(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT payload FROM cache_entries").fetchone()["payload"] == "{}"
        assert conn.execute("SELECT COUNT(*) FROM ecommerce_snapshots").fetchone()[0] == 0


def test_save_and_previous_roundtrip(store: SnapshotStore) -> None:
    store.save(snapshot(fetched_at=NOW - timedelta(days=1)))
    store.save(snapshot(page_price=24.99))

    previous = store.previous("amazon_us", ASIN, before=NOW + timedelta(minutes=1))

    assert previous is not None
    assert previous.page_price == 24.99
    assert previous.source_url.endswith(f"/dp/{ASIN}")
    assert previous.fetched_at == NOW


def test_availability_roundtrip(store: SnapshotStore) -> None:
    store.save(snapshot(availability="in_stock"))

    latest = store.latest_per_asin(since=NOW - timedelta(days=1))

    assert [item.availability for item in latest] == ["in_stock"]


def test_legacy_row_with_null_availability_reads_unknown(
    store: SnapshotStore, tmp_path: Path
) -> None:
    store.save(snapshot(fetched_at=NOW - timedelta(days=1)))
    with closing(sqlite3.connect(tmp_path / "retrieval.db")) as conn:
        conn.execute("UPDATE ecommerce_snapshots SET availability = NULL")
        conn.commit()

    previous = store.previous("amazon_us", ASIN, before=NOW + timedelta(minutes=1))

    assert previous is not None
    assert previous.availability == "unknown"


def test_schema_upgrades_v3_database_with_availability_column(tmp_path: Path) -> None:
    db_path = tmp_path / "retrieval.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            "CREATE TABLE ecommerce_snapshots ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, marketplace TEXT NOT NULL, "
            "asin TEXT NOT NULL, title TEXT, list_price REAL, page_price REAL, "
            "currency TEXT, package_count INTEGER NOT NULL DEFAULT 1, "
            "promo_type TEXT NOT NULL, promo_text TEXT, estimated_final_price REAL, "
            "field_status TEXT NOT NULL, captured_at TEXT NOT NULL, fetched_at TEXT NOT NULL, "
            "source TEXT NOT NULL, source_url TEXT NOT NULL);"
            "INSERT INTO ecommerce_snapshots "
            "(marketplace, asin, title, page_price, currency, package_count, promo_type, "
            "field_status, captured_at, fetched_at, source, source_url) "
            "VALUES ('amazon_us', 'B0EXAMPLE1', 'Example Widget', 29.99, 'USD', 1, 'none', "
            "'{\"page_price\": \"ok\"}', '2026-12-01T00:00:00+00:00', "
            "'2026-12-01T00:00:00+00:00', 'amazon_page', "
            "'https://www.amazon.com/dp/B0EXAMPLE1');"
            "PRAGMA user_version = 3;"
        )

    init_db(db_path)
    init_db(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(ecommerce_snapshots)")}
    assert "availability" in columns

    previous = SnapshotStore(db_path).previous("amazon_us", ASIN, before=NOW)
    assert previous is not None
    assert previous.availability == "unknown"


def test_previous_excludes_snapshots_at_or_after_boundary(store: SnapshotStore) -> None:
    store.save(snapshot())

    assert store.previous("amazon_us", ASIN, before=NOW) is None


def test_previous_is_scoped_to_asin(store: SnapshotStore) -> None:
    store.save(snapshot(asin="B0OTHER001", page_price=9.99, fetched_at=NOW - timedelta(hours=2)))

    assert store.previous("amazon_us", ASIN, before=NOW) is None


def test_latest_per_asin_returns_newest_snapshot(store: SnapshotStore) -> None:
    store.save(snapshot(page_price=30.0, fetched_at=NOW - timedelta(hours=3)))
    store.save(snapshot(page_price=28.0, fetched_at=NOW - timedelta(hours=1)))

    latest = store.latest_per_asin(since=NOW - timedelta(days=1))

    assert len(latest) == 1
    assert latest[0].page_price == 28.0


def test_purge_before_removes_only_old_rows(store: SnapshotStore) -> None:
    store.save(snapshot(fetched_at=NOW - timedelta(days=91)))
    store.save(snapshot(page_price=27.0, fetched_at=NOW - timedelta(days=10)))

    deleted = store.purge_before(NOW - timedelta(days=90))

    assert deleted == 1
    remaining = store.latest_per_asin(since=NOW - timedelta(days=365))
    assert [item.page_price for item in remaining] == [27.0]


def test_alert_dedup_is_scoped_by_kind(store: SnapshotStore) -> None:
    store.record_alert("amazon_us", ASIN, "change", now=NOW)

    assert store.has_alert_since("amazon_us", ASIN, "change", since=NOW - timedelta(hours=24))
    assert not store.has_alert_since("amazon_us", ASIN, "no_data", since=NOW - timedelta(hours=24))
    assert not store.has_alert_since("amazon_us", ASIN, "change", since=NOW + timedelta(seconds=1))


def test_saving_same_fetch_is_idempotent(store: SnapshotStore) -> None:
    store.save(snapshot())
    store.save(snapshot())

    assert len(store.latest_per_asin(since=NOW - timedelta(days=1))) == 1


def test_notified_state_roundtrip_and_upsert(store: SnapshotStore) -> None:
    assert store.get_notified("amazon_us", ASIN) is None

    store.set_notified(snapshot(page_price=29.99), now=NOW)
    store.set_notified(snapshot(page_price=24.99), now=NOW)

    notified = store.get_notified("amazon_us", ASIN)
    assert notified is not None
    assert notified.page_price == 24.99


def test_legacy_notified_payload_without_availability_validates(
    store: SnapshotStore, tmp_path: Path
) -> None:
    legacy = snapshot().model_dump_json().replace(',"availability":"unknown"', "")
    with closing(sqlite3.connect(tmp_path / "retrieval.db")) as conn:
        conn.execute(
            "INSERT INTO ecommerce_notified_state (marketplace, asin, payload, updated_at) "
            "VALUES (?, ?, ?, ?)",
            ("amazon_us", ASIN, legacy, NOW.isoformat()),
        )
        conn.commit()

    notified = store.get_notified("amazon_us", ASIN)

    assert notified is not None
    assert notified.availability == "unknown"


def test_notified_state_is_scoped_to_asin(store: SnapshotStore) -> None:
    store.set_notified(snapshot(asin="B0OTHER001", page_price=9.99), now=NOW)

    assert store.get_notified("amazon_us", ASIN) is None


def test_record_change_delivery_advances_state_and_log(store: SnapshotStore) -> None:
    store.record_change_delivery(snapshot(page_price=24.99), now=NOW)

    notified = store.get_notified("amazon_us", ASIN)
    assert notified is not None
    assert notified.page_price == 24.99
    assert store.has_alert_since("amazon_us", ASIN, "change", since=NOW - timedelta(hours=1))
