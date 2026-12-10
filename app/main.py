"""FastAPI application factory and process entry point."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app import __version__
from app.adapters.amazon_page import RobotsCache
from app.api.deprecation import DeprecationMiddleware
from app.api.router import api_router
from app.config import Settings, get_settings
from app.errors import ApiError, ErrorCode
from app.http_client import build_http_client
from app.logging_config import request_id_var, setup_logging
from app.models.errors import ErrorDetail, ErrorEnvelope
from app.rate_limit import CallerRateLimiter, UpstreamLimiter
from app.services.ecommerce import CircuitBreaker
from app.services.egress import EgressCache
from app.store.cache import CacheStore
from app.store.schema import init_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

access_logger = logging.getLogger("app.access")
logger = logging.getLogger("app.lifespan")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach a request id, emit one structured access log per request."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            access_logger.info(
                "request completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            request_id_var.reset(token)


async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    envelope = ErrorEnvelope(
        error=ErrorDetail(
            code=exc.code,
            message=exc.message,
            request_id=request_id_var.get(),
            upstream_status=exc.upstream_status,
        )
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=envelope.model_dump(mode="json"),
        headers=exc.headers,
    )


async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    location = ".".join(str(part) for part in first.get("loc", ()))
    envelope = ErrorEnvelope(
        error=ErrorDetail(
            code=ErrorCode.INVALID_REQUEST,
            message=f"invalid request parameter: {location}",
            request_id=request_id_var.get(),
        )
    )
    return JSONResponse(
        status_code=422,
        content=envelope.model_dump(mode="json"),
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the ASGI app; tests inject settings instead of reading the env."""
    resolved = settings or get_settings()
    setup_logging(resolved.log_level)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        # 任务契约与缓存共用一个 SQLite 文件，schema 初始化不受缓存开关影响。
        init_db(resolved.sqlite_path)
        cache_store = CacheStore(resolved.sqlite_path) if resolved.cache_enabled else None
        purge_task: asyncio.Task[None] | None = None
        if cache_store is not None:
            try:
                cache_store.purge_expired()
            except sqlite3.Error:
                # 清理失败不应阻塞启动，缓存读写仍会各自记录错误。
                logger.warning("initial cache purge failed", exc_info=True)
            purge_task = asyncio.create_task(_purge_cache_daily(cache_store))
        application.state.cache_store = cache_store
        application.state.caller_limiter = CallerRateLimiter(resolved.rate_limit_per_minute)
        application.state.upstream_limiter = UpstreamLimiter(
            resolved.upstream_rate_limit_per_minute
        )
        # 熔断与 robots 缓存必须跨请求存活：service 每请求新建，状态放 app.state。
        application.state.ecommerce_breaker = CircuitBreaker()
        application.state.robots_cache = RobotsCache()
        application.state.egress_cache = EgressCache()
        application.state.http_client = build_http_client(resolved)
        try:
            yield
        finally:
            if purge_task is not None:
                purge_task.cancel()
                with suppress(asyncio.CancelledError):
                    await purge_task
            await application.state.http_client.aclose()

    app = FastAPI(
        title="Overseas Retrieval Hub",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    # 先加弃用中间件、后加请求上下文：后者必须留在最外层，
    # 这样 426 提前返回时也能拿到 request_id 并写访问日志。
    app.add_middleware(DeprecationMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.add_exception_handler(ApiError, _api_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error_handler)  # type: ignore[arg-type]
    app.include_router(api_router)
    return app


app = create_app()


async def _purge_cache_daily(cache: CacheStore) -> None:
    """Drop expired cache rows once a day without touching the request path."""
    while True:
        await asyncio.sleep(24 * 60 * 60)
        try:
            await asyncio.to_thread(cache.purge_expired)
        except sqlite3.Error:
            # 单次失败不能让清理任务永久退出。
            logger.warning("daily cache purge failed", exc_info=True)
