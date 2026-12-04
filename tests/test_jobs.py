"""任务队列契约测试：幂等入队、租约、完成与失败重试，面向未来国内计算面 worker。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.models.tasks import JobCreate, JobStatus, JobType
from app.store.jobs import JobStore
from app.store.schema import init_db

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> JobStore:
    db_path = tmp_path / "jobs.db"
    init_db(db_path)
    return JobStore(db_path)


def _spec(**overrides: object) -> JobCreate:
    values: dict[str, object] = {
        "job_type": JobType.EXTRACT_TEXT,
        "payload": {"url": "https://example.org/article", "html": "<html></html>"},
        "source_url": "https://example.org/article",
    }
    values.update(overrides)
    return JobCreate(**values)  # type: ignore[arg-type]


def test_enqueue_creates_pending_job(store: JobStore) -> None:
    job, created = store.enqueue(_spec(), now=NOW)

    assert created is True
    assert job.id > 0
    assert job.status is JobStatus.PENDING
    assert job.attempts == 0
    assert job.job_type is JobType.EXTRACT_TEXT
    assert job.payload == {"url": "https://example.org/article", "html": "<html></html>"}
    assert store.get(job.id) == job


def test_enqueue_is_idempotent_by_key(store: JobStore) -> None:
    job, created = store.enqueue(_spec(idempotency_key="hash-1"), now=NOW)
    again, created_again = store.enqueue(
        _spec(idempotency_key="hash-1", payload={"url": "https://example.org/other"}),
        now=NOW + timedelta(seconds=1),
    )

    assert created is True
    assert created_again is False
    assert again.id == job.id
    assert again.payload == job.payload


def test_enqueue_derives_idempotency_key_from_payload(store: JobStore) -> None:
    first, _ = store.enqueue(_spec(), now=NOW)
    second, created = store.enqueue(_spec(), now=NOW)

    assert created is False
    assert second.id == first.id


def test_lease_marks_job_leased_and_counts_attempt(store: JobStore) -> None:
    job, _ = store.enqueue(_spec(), now=NOW)

    leased = store.lease(owner="worker-1", limit=1, lease_seconds=60, now=NOW)

    assert [item.id for item in leased] == [job.id]
    assert leased[0].status is JobStatus.LEASED
    assert leased[0].lease_owner == "worker-1"
    assert leased[0].attempts == 1
    assert leased[0].lease_expires_at == NOW + timedelta(seconds=60)


def test_lease_skips_job_held_by_another_worker(store: JobStore) -> None:
    store.enqueue(_spec(), now=NOW)
    store.lease(owner="worker-1", limit=1, lease_seconds=60, now=NOW)

    leaked = store.lease(
        owner="worker-2",
        limit=1,
        lease_seconds=60,
        now=NOW + timedelta(seconds=10),
    )

    assert leaked == []


def test_lease_reclaims_expired_lease(store: JobStore) -> None:
    store.enqueue(_spec(max_attempts=3), now=NOW)
    store.lease(owner="worker-1", limit=1, lease_seconds=30, now=NOW)

    reclaimed = store.lease(
        owner="worker-2",
        limit=1,
        lease_seconds=30,
        now=NOW + timedelta(seconds=31),
    )

    assert len(reclaimed) == 1
    assert reclaimed[0].lease_owner == "worker-2"
    assert reclaimed[0].attempts == 2


def test_lease_drops_job_that_exhausted_attempts(store: JobStore) -> None:
    store.enqueue(_spec(max_attempts=1), now=NOW)
    store.lease(owner="worker-1", limit=1, lease_seconds=30, now=NOW)

    leaked = store.lease(
        owner="worker-2",
        limit=1,
        lease_seconds=30,
        now=NOW + timedelta(seconds=31),
    )

    assert leaked == []
    job = store.get(1)
    assert job is not None
    assert job.status is JobStatus.FAILED


def test_complete_requires_matching_owner(store: JobStore) -> None:
    job, _ = store.enqueue(_spec(), now=NOW)
    store.lease(owner="worker-1", limit=1, lease_seconds=60, now=NOW)

    assert store.complete(job.id, owner="worker-2", result={"text": "x"}, now=NOW) is False
    assert store.complete(job.id, owner="worker-1", result={"text": "x"}, now=NOW) is True

    stored = store.get(job.id)
    assert stored is not None
    assert stored.status is JobStatus.SUCCEEDED
    assert stored.result == {"text": "x"}
    assert stored.finished_at == NOW


def test_fail_requeues_job_until_attempts_exhausted(store: JobStore) -> None:
    job, _ = store.enqueue(_spec(max_attempts=2), now=NOW)

    store.lease(owner="worker-1", limit=1, lease_seconds=60, now=NOW)
    assert store.fail(job.id, owner="worker-1", error="timeout", now=NOW) is True

    retryable = store.get(job.id)
    assert retryable is not None
    assert retryable.status is JobStatus.PENDING
    assert retryable.last_error == "timeout"

    store.lease(owner="worker-2", limit=1, lease_seconds=60, now=NOW)
    assert store.fail(job.id, owner="worker-2", error="timeout again", now=NOW) is True

    exhausted = store.get(job.id)
    assert exhausted is not None
    assert exhausted.status is JobStatus.FAILED
    assert exhausted.attempts == 2


def test_lease_orders_by_creation(store: JobStore) -> None:
    first, _ = store.enqueue(_spec(payload={"n": 1}), now=NOW)
    second, _ = store.enqueue(_spec(payload={"n": 2}), now=NOW + timedelta(seconds=1))

    leased = store.lease(
        owner="worker-1",
        limit=2,
        lease_seconds=60,
        now=NOW + timedelta(seconds=2),
    )

    assert [item.id for item in leased] == [first.id, second.id]
