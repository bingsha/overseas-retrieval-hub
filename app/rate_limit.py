"""In-process token buckets for caller protection and upstream throttling.

Two independent limits exist:

- caller limit: one bucket per caller fingerprint, rejects with 429;
- upstream limit: one bucket per provider, waits briefly instead of failing
  so a cold cache does not turn into user-visible errors.

Both are per-process, which is correct for the single-worker deployment.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class TokenBucket:
    """Classic token bucket with an injectable clock for tests."""

    def __init__(
        self,
        *,
        capacity: int,
        refill_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        if refill_per_second <= 0:
            raise ValueError("refill_per_second must be positive")
        self._capacity = float(capacity)
        self._refill_per_second = refill_per_second
        self._clock = clock
        self._tokens = float(capacity)
        self._updated_at = clock()

    def try_acquire(self) -> float | None:
        """Consume one token; return retry-after seconds when the bucket is empty."""
        now = self._clock()
        elapsed = max(0.0, now - self._updated_at)
        self._updated_at = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self._refill_per_second)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return None
        return (1.0 - self._tokens) / self._refill_per_second

    def force_consume(self) -> None:
        """Consume after an awaited refill, tolerating small concurrent overshoot."""
        self._tokens = max(0.0, self._tokens - 1.0)


class CallerRateLimiter:
    """Per-caller request budget; ``per_minute=0`` disables the limit."""

    def __init__(
        self,
        per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_minute = per_minute
        self._clock = clock
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def check(self, caller_id: str) -> float | None:
        """Return retry-after seconds when the caller must wait, else ``None``."""
        if self._per_minute <= 0:
            return None
        with self._lock:
            bucket = self._buckets.get(caller_id)
            if bucket is None:
                bucket = TokenBucket(
                    capacity=self._per_minute,
                    refill_per_second=self._per_minute / 60.0,
                    clock=self._clock,
                )
                self._buckets[caller_id] = bucket
            return bucket.try_acquire()


class UpstreamLimiter:
    """Per-provider budget shared by every adapter; waits instead of failing."""

    def __init__(
        self,
        per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._per_minute = per_minute
        self._clock = clock
        self._sleep = sleep
        self._buckets: dict[str, TokenBucket] = {}

    async def acquire(self, source: str) -> None:
        if self._per_minute <= 0:
            return
        bucket = self._buckets.get(source)
        if bucket is None:
            bucket = TokenBucket(
                capacity=self._per_minute,
                refill_per_second=self._per_minute / 60.0,
                clock=self._clock,
            )
            self._buckets[source] = bucket
        retry_after = bucket.try_acquire()
        if retry_after is not None:
            await self._sleep(retry_after)
            bucket.force_consume()
