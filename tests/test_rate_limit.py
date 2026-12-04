"""限流测试：调用方令牌桶返回 429、上游节流等待与令牌桶计算。"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.rate_limit import CallerRateLimiter, TokenBucket, UpstreamLimiter

AUTH = {"Authorization": "Bearer test-token"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_token_bucket_allows_burst_up_to_capacity() -> None:
    clock = FakeClock()
    bucket = TokenBucket(capacity=2, refill_per_second=1 / 60, clock=clock)

    assert bucket.try_acquire() is None
    assert bucket.try_acquire() is None
    assert bucket.try_acquire() is not None


def test_token_bucket_reports_retry_after() -> None:
    clock = FakeClock()
    bucket = TokenBucket(capacity=1, refill_per_second=1 / 10, clock=clock)
    bucket.try_acquire()

    retry_after = bucket.try_acquire()

    assert retry_after == pytest.approx(10.0)


def test_token_bucket_refills_over_time() -> None:
    clock = FakeClock()
    bucket = TokenBucket(capacity=1, refill_per_second=1 / 10, clock=clock)
    bucket.try_acquire()

    clock.advance(10)
    assert bucket.try_acquire() is None


def test_caller_limiter_tracks_callers_separately() -> None:
    limiter = CallerRateLimiter(per_minute=1, clock=FakeClock())

    assert limiter.check("caller-a") is None
    assert limiter.check("caller-a") is not None
    assert limiter.check("caller-b") is None


def test_caller_limiter_disabled_when_zero() -> None:
    limiter = CallerRateLimiter(per_minute=0)

    for _ in range(100):
        assert limiter.check("caller-a") is None


def test_rate_limited_request_returns_429(settings: Settings) -> None:
    limited = settings.model_copy(update={"rate_limit_per_minute": 1})

    def build(_settings: Settings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))

    with TestClient(create_app(limited)) as client:
        first = client.get("/v1/health", headers=AUTH)
        second = client.get("/v1/health", headers=AUTH)

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "rate_limited"
    assert int(second.headers["retry-after"]) >= 1


def test_public_healthz_is_not_rate_limited(settings: Settings) -> None:
    limited = settings.model_copy(update={"rate_limit_per_minute": 1})

    with TestClient(create_app(limited)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/healthz").status_code == 200


def test_upstream_limiter_waits_for_token() -> None:
    clock = FakeClock()
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    async def scenario() -> None:
        limiter = UpstreamLimiter(
            per_minute=1,
            clock=clock,
            sleep=fake_sleep,
        )
        await limiter.acquire("github")
        await limiter.acquire("github")
        await limiter.acquire("openalex")

    asyncio.run(scenario())

    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(60.0)


def test_upstream_limiter_disabled_when_zero() -> None:
    async def scenario() -> None:
        limiter = UpstreamLimiter(per_minute=0)
        for _ in range(50):
            await limiter.acquire("github")

    asyncio.run(scenario())


def test_rate_limited_error_keeps_request_id(settings: Settings) -> None:
    limited = settings.model_copy(update={"rate_limit_per_minute": 1})

    with TestClient(create_app(limited)) as client:
        client.get("/v1/health", headers=AUTH)
        second = client.get("/v1/health", headers=AUTH)

    assert second.json()["error"]["request_id"] == second.headers["X-Request-ID"]
