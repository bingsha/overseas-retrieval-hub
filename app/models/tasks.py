"""Task contract for the future domestic compute-plane worker.

The gateway only enqueues and observes these jobs; the worker that performs
text extraction, PDF parsing, embedding and FTS indexing lives outside this
process. Keeping the contract here means both sides share one definition.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class JobType(StrEnum):
    EXTRACT_TEXT = "extract_text"
    PARSE_PDF = "parse_pdf"
    EMBEDDING = "embedding"
    INDEX_DOCUMENT = "index_document"


class JobStatus(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobCreate(BaseModel):
    """Input contract for enqueuing a compute task."""

    model_config = ConfigDict(extra="forbid")

    job_type: JobType
    payload: dict[str, Any]
    source_url: str
    idempotency_key: str | None = None
    max_attempts: int = Field(default=3, ge=1, le=10)

    def resolved_idempotency_key(self) -> str:
        """Stable key so retried enqueues never create duplicate work."""
        if self.idempotency_key:
            return self.idempotency_key
        canonical = json.dumps(
            {"job_type": self.job_type.value, "payload": self.payload},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class JobRecord(BaseModel):
    """Persisted job state exchanged between gateway and worker."""

    model_config = ConfigDict(extra="forbid")

    id: int
    job_type: JobType
    idempotency_key: str
    payload: dict[str, Any]
    source_url: str
    status: JobStatus
    attempts: int
    max_attempts: int
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    result: dict[str, Any] | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None
