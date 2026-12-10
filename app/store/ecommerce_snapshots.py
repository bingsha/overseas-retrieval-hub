"""Snapshot history for the e-commerce watchlist.

Every row keeps ``source_url``, ``fetched_at`` and ``source`` so a historical
price can always be traced back to the page it was read from. Prices stay NULL
when unknown; no sentinel values are written.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.models.ecommerce import EcommerceSnapshot
from app.store.schema import connect

if TYPE_CHECKING:
    from pathlib import Path
    from sqlite3 import Row


class SnapshotStore:
    """Append-only snapshot history plus the alert de-duplication log."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def save(self, snapshot: EcommerceSnapshot) -> None:
        """Persist a snapshot; re-saving the same fetch is a no-op.

        当日缓存命中会让 API 与任务拿到同一 ``fetched_at`` 的快照，按
        ``(marketplace, asin, fetched_at)`` 去重避免历史出现重复行。
        """
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO ecommerce_snapshots "
                "(marketplace, asin, title, list_price, page_price, currency, package_count, "
                "promo_type, promo_text, estimated_final_price, availability, field_status, "
                "captured_at, fetched_at, source, source_url) "
                "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM ecommerce_snapshots "
                "  WHERE marketplace = ? AND asin = ? AND fetched_at = ?"
                ")",
                (
                    snapshot.marketplace,
                    snapshot.asin,
                    snapshot.title,
                    snapshot.list_price,
                    snapshot.page_price,
                    snapshot.currency,
                    snapshot.package_count,
                    snapshot.promo_type,
                    snapshot.promo_text,
                    snapshot.estimated_final_price,
                    snapshot.availability,
                    json.dumps(snapshot.field_status, ensure_ascii=False),
                    _format(snapshot.captured_at),
                    _format(snapshot.fetched_at),
                    snapshot.source,
                    snapshot.source_url,
                    snapshot.marketplace,
                    snapshot.asin,
                    _format(snapshot.fetched_at),
                ),
            )
            conn.commit()

    def previous(
        self,
        marketplace: str,
        asin: str,
        *,
        before: datetime,
    ) -> EcommerceSnapshot | None:
        """Newest snapshot strictly earlier than ``before``."""
        with connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT marketplace, asin, title, list_price, page_price, currency, "
                "package_count, promo_type, promo_text, estimated_final_price, availability, "
                "field_status, captured_at, fetched_at, source, source_url "
                "FROM ecommerce_snapshots "
                "WHERE marketplace = ? AND asin = ? AND fetched_at < ? "
                "ORDER BY fetched_at DESC, id DESC LIMIT 1",
                (marketplace, asin, _format(before)),
            ).fetchone()
        return _to_snapshot(row) if row is not None else None

    def latest_per_asin(self, *, since: datetime) -> list[EcommerceSnapshot]:
        """Newest snapshot per ASIN for rows captured at or after ``since``."""
        with connect(self._db_path) as conn:
            rows = conn.execute(
                "SELECT s.marketplace, s.asin, s.title, s.list_price, s.page_price, "
                "s.currency, s.package_count, s.promo_type, s.promo_text, "
                "s.estimated_final_price, s.availability, s.field_status, s.captured_at, "
                "s.fetched_at, s.source, s.source_url "
                "FROM ecommerce_snapshots AS s "
                "WHERE s.fetched_at >= ? AND NOT EXISTS ("
                "  SELECT 1 FROM ecommerce_snapshots AS later "
                "  WHERE later.marketplace = s.marketplace AND later.asin = s.asin "
                "    AND (later.fetched_at > s.fetched_at "
                "         OR (later.fetched_at = s.fetched_at AND later.id > s.id))"
                ") ORDER BY s.marketplace, s.asin",
                (_format(since),),
            ).fetchall()
        return [_to_snapshot(row) for row in rows]

    def purge_before(self, cutoff: datetime) -> int:
        with connect(self._db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM ecommerce_snapshots WHERE fetched_at < ?",
                (_format(cutoff),),
            )
            return cursor.rowcount

    def record_alert(
        self,
        marketplace: str,
        asin: str,
        alert_kind: str,
        *,
        now: datetime | None = None,
    ) -> None:
        timestamp = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO ecommerce_alert_log (marketplace, asin, alert_kind, sent_at) "
                "VALUES (?, ?, ?, ?)",
                (marketplace, asin, alert_kind, _format(timestamp)),
            )
            conn.commit()

    def has_alert_since(
        self,
        marketplace: str,
        asin: str,
        alert_kind: str,
        *,
        since: datetime,
    ) -> bool:
        with connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM ecommerce_alert_log "
                "WHERE marketplace = ? AND asin = ? AND alert_kind = ? AND sent_at >= ? "
                "LIMIT 1",
                (marketplace, asin, alert_kind, _format(since)),
            ).fetchone()
        return row is not None

    def get_notified(self, marketplace: str, asin: str) -> EcommerceSnapshot | None:
        """Snapshot last successfully told to the user, if any."""
        with connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT payload FROM ecommerce_notified_state WHERE marketplace = ? AND asin = ?",
                (marketplace, asin),
            ).fetchone()
        if row is None:
            return None
        try:
            return EcommerceSnapshot.model_validate_json(row["payload"])
        except ValueError:
            return None

    def set_notified(
        self,
        snapshot: EcommerceSnapshot,
        *,
        now: datetime | None = None,
    ) -> None:
        updated_at = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO ecommerce_notified_state (marketplace, asin, payload, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(marketplace, asin) DO UPDATE SET "
                "payload = excluded.payload, updated_at = excluded.updated_at",
                (
                    snapshot.marketplace,
                    snapshot.asin,
                    snapshot.model_dump_json(),
                    _format(updated_at),
                ),
            )
            conn.commit()

    def record_change_delivery(
        self,
        snapshot: EcommerceSnapshot,
        *,
        now: datetime | None = None,
    ) -> None:
        """Record a delivered change alert and advance the notified baseline atomically.

        两次写入放在同一事务里：要么都生效，要么都不生效，避免出现
        「告警已送达但基线未推进」导致次日重复告警。
        """
        sent_at = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO ecommerce_alert_log (marketplace, asin, alert_kind, sent_at) "
                "VALUES (?, ?, 'change', ?)",
                (snapshot.marketplace, snapshot.asin, _format(sent_at)),
            )
            conn.execute(
                "INSERT INTO ecommerce_notified_state (marketplace, asin, payload, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(marketplace, asin) DO UPDATE SET "
                "payload = excluded.payload, updated_at = excluded.updated_at",
                (
                    snapshot.marketplace,
                    snapshot.asin,
                    snapshot.model_dump_json(),
                    _format(sent_at),
                ),
            )
            conn.commit()


def _to_snapshot(row: Row) -> EcommerceSnapshot:
    return EcommerceSnapshot(
        marketplace=row["marketplace"],
        asin=row["asin"],
        title=row["title"],
        list_price=row["list_price"],
        page_price=row["page_price"],
        currency=row["currency"],
        package_count=int(row["package_count"]),
        promo_type=row["promo_type"],
        promo_text=row["promo_text"],
        estimated_final_price=row["estimated_final_price"],
        availability=row["availability"] or "unknown",
        field_status=json.loads(row["field_status"]),
        captured_at=datetime.fromisoformat(row["captured_at"]),
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
        source=row["source"],
        source_url=row["source_url"],
    )


def _format(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()
