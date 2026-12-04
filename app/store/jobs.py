"""Lease-based job queue used to dispatch CPU-heavy work to external workers.

Workers pull jobs (the domestic compute plane has no public inbound port),
hold a lease while processing, then complete or fail the job. An expired lease
returns the job to ``pending`` until ``max_attempts`` is exhausted.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.models.tasks import JobCreate, JobRecord, JobStatus, JobType
from app.store.schema import connect

if TYPE_CHECKING:
    from pathlib import Path
    from sqlite3 import Row


class JobStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def enqueue(self, spec: JobCreate, *, now: datetime | None = None) -> tuple[JobRecord, bool]:
        """Insert a job; return the stored record and whether it was created."""
        timestamp = now or datetime.now(UTC)
        idempotency_key = spec.resolved_idempotency_key()
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "INSERT INTO jobs "
                "(job_type, idempotency_key, payload, source_url, status, attempts, "
                "max_attempts, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?) "
                "ON CONFLICT(idempotency_key) DO NOTHING",
                (
                    spec.job_type.value,
                    idempotency_key,
                    json.dumps(spec.payload, ensure_ascii=False),
                    spec.source_url,
                    JobStatus.PENDING.value,
                    spec.max_attempts,
                    _format(timestamp),
                    _format(timestamp),
                ),
            )
            created = cursor.rowcount == 1
            if created:
                job_id = int(cursor.lastrowid or 0)
            else:
                row = conn.execute(
                    "SELECT id FROM jobs WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                job_id = int(row["id"])
            conn.commit()
        record = self.get(job_id)
        if record is None:  # pragma: no cover - insert or lookup must succeed
            raise RuntimeError("enqueued job could not be read back")
        return record, created

    def lease(
        self,
        *,
        owner: str,
        limit: int = 1,
        lease_seconds: int = 60,
        now: datetime | None = None,
    ) -> list[JobRecord]:
        """Claim up to ``limit`` pending or expired jobs for ``owner``."""
        timestamp = now or datetime.now(UTC)
        expires_at = timestamp + timedelta(seconds=lease_seconds)
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            # 租约过期且尝试次数已用尽的任务直接判失败，不再放回队列。
            conn.execute(
                "UPDATE jobs SET status = ?, finished_at = ?, updated_at = ?, "
                "lease_owner = NULL, lease_expires_at = NULL, "
                "last_error = COALESCE(last_error, 'lease expired after maximum attempts') "
                "WHERE status = ? AND lease_expires_at <= ? AND attempts >= max_attempts",
                (
                    JobStatus.FAILED.value,
                    _format(timestamp),
                    _format(timestamp),
                    JobStatus.LEASED.value,
                    _format(timestamp),
                ),
            )
            rows = conn.execute(
                "SELECT id FROM jobs "
                "WHERE status = ? OR (status = ? AND lease_expires_at <= ?) "
                "ORDER BY created_at, id LIMIT ?",
                (
                    JobStatus.PENDING.value,
                    JobStatus.LEASED.value,
                    _format(timestamp),
                    limit,
                ),
            ).fetchall()
            job_ids = [int(row["id"]) for row in rows]
            for job_id in job_ids:
                conn.execute(
                    "UPDATE jobs SET status = ?, lease_owner = ?, lease_expires_at = ?, "
                    "attempts = attempts + 1, updated_at = ? WHERE id = ?",
                    (
                        JobStatus.LEASED.value,
                        owner,
                        _format(expires_at),
                        _format(timestamp),
                        job_id,
                    ),
                )
            conn.commit()
        return [record for job_id in job_ids if (record := self.get(job_id)) is not None]

    def complete(
        self,
        job_id: int,
        *,
        owner: str,
        result: dict[str, Any],
        now: datetime | None = None,
    ) -> bool:
        timestamp = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            cursor = conn.execute(
                "UPDATE jobs SET status = ?, result = ?, lease_owner = NULL, "
                "lease_expires_at = NULL, finished_at = ?, updated_at = ? "
                "WHERE id = ? AND status = ? AND lease_owner = ? AND lease_expires_at > ?",
                (
                    JobStatus.SUCCEEDED.value,
                    json.dumps(result, ensure_ascii=False),
                    _format(timestamp),
                    _format(timestamp),
                    job_id,
                    JobStatus.LEASED.value,
                    owner,
                    _format(timestamp),
                ),
            )
            return cursor.rowcount == 1

    def fail(
        self,
        job_id: int,
        *,
        owner: str,
        error: str,
        now: datetime | None = None,
    ) -> bool:
        """Record a failure; requeue until attempts are exhausted."""
        timestamp = now or datetime.now(UTC)
        with connect(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT attempts, max_attempts FROM jobs "
                "WHERE id = ? AND status = ? AND lease_owner = ?",
                (job_id, JobStatus.LEASED.value, owner),
            ).fetchone()
            if row is None:
                conn.commit()
                return False
            exhausted = int(row["attempts"]) >= int(row["max_attempts"])
            conn.execute(
                "UPDATE jobs SET status = ?, last_error = ?, lease_owner = NULL, "
                "lease_expires_at = NULL, finished_at = ?, updated_at = ? WHERE id = ?",
                (
                    JobStatus.FAILED.value if exhausted else JobStatus.PENDING.value,
                    error,
                    _format(timestamp) if exhausted else None,
                    _format(timestamp),
                    job_id,
                ),
            )
            conn.commit()
            return True

    def get(self, job_id: int) -> JobRecord | None:
        with connect(self._db_path) as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _to_record(row) if row is not None else None


def _to_record(row: Row) -> JobRecord:
    return JobRecord(
        id=int(row["id"]),
        job_type=JobType(row["job_type"]),
        idempotency_key=row["idempotency_key"],
        payload=json.loads(row["payload"]),
        source_url=row["source_url"],
        status=JobStatus(row["status"]),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        lease_owner=row["lease_owner"],
        lease_expires_at=_parse(row["lease_expires_at"]),
        result=json.loads(row["result"]) if row["result"] else None,
        last_error=row["last_error"],
        created_at=_parse(row["created_at"]),
        updated_at=_parse(row["updated_at"]),
        finished_at=_parse(row["finished_at"]),
    )


def _format(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
