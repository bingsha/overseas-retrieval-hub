"""SQLite schema definition and versioned migrations.

The database holds three concerns: a TTL response cache, the async job queue
whose contract is shared with the future domestic compute-plane worker, and the
e-commerce snapshot history with its alert log. Schema changes must bump
``SCHEMA_VERSION`` and register a migration step here.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from sqlite3 import Connection

SCHEMA_VERSION = 4

_V1_SQL = """
CREATE TABLE IF NOT EXISTS cache_entries (
    cache_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_cache_entries_expires ON cache_entries(expires_at);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL,
    source_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'leased', 'succeeded', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    lease_owner TEXT,
    lease_expires_at TEXT,
    result TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
"""

# v2: 电商快照历史与告警日志。价格列可空：缺失即 NULL，不写哨兵值。
_V2_SQL = """
CREATE TABLE IF NOT EXISTS ecommerce_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace TEXT NOT NULL,
    asin TEXT NOT NULL,
    title TEXT,
    list_price REAL,
    page_price REAL,
    currency TEXT,
    package_count INTEGER NOT NULL DEFAULT 1,
    promo_type TEXT NOT NULL,
    promo_text TEXT,
    estimated_final_price REAL,
    field_status TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ecommerce_snapshots_asin
    ON ecommerce_snapshots(marketplace, asin, fetched_at DESC);
CREATE INDEX IF NOT EXISTS idx_ecommerce_snapshots_fetched
    ON ecommerce_snapshots(fetched_at);

CREATE TABLE IF NOT EXISTS ecommerce_alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace TEXT NOT NULL,
    asin TEXT NOT NULL,
    alert_kind TEXT NOT NULL CHECK (alert_kind IN ('change', 'no_data')),
    sent_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ecommerce_alert_log_lookup
    ON ecommerce_alert_log(marketplace, asin, alert_kind, sent_at DESC);
"""

# v3: 通知基线。只保存「上次成功告知用户」的快照，用于告警比较；
# 与快照历史解耦后，推送失败不会阻塞历史落库，也不会因历史推进而丢告警。
_V3_SQL = """
CREATE TABLE IF NOT EXISTS ecommerce_notified_state (
    marketplace TEXT NOT NULL,
    asin TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (marketplace, asin)
);
"""


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a short-lived connection with WAL and autocommit semantics.

    Callers that need multi-statement atomicity start an explicit
    ``BEGIN IMMEDIATE`` transaction themselves.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        yield conn
    finally:
        conn.close()


def _column_exists(conn: Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(row["name"] == column for row in rows)


def _migrate_v1(conn: Connection) -> None:
    conn.executescript(_V1_SQL)


def _migrate_v2(conn: Connection) -> None:
    conn.executescript(_V2_SQL)


def _migrate_v3(conn: Connection) -> None:
    conn.executescript(_V3_SQL)


def _migrate_v4(conn: Connection) -> None:
    """v4: ecommerce_snapshots 增加可空 availability 列。"""
    if not _column_exists(conn, "ecommerce_snapshots", "availability"):
        conn.execute("ALTER TABLE ecommerce_snapshots ADD COLUMN availability TEXT")


_MIGRATIONS = {
    1: _migrate_v1,
    2: _migrate_v2,
    3: _migrate_v3,
    4: _migrate_v4,
}


def init_db(db_path: Path) -> None:
    """Create or migrate the SQLite file; safe to call on every startup."""
    with connect(db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for target in range(version + 1, SCHEMA_VERSION + 1):
            _MIGRATIONS[target](conn)
            conn.execute("PRAGMA user_version = " + str(target))
