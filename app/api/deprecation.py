"""弃用与退役机制（RFC 9745 Deprecation、RFC 8594 Sunset）。

进程内登记表当前为空；发生 S2/S3 变更时登记具体路径即生效，
不需要改路由代码。退役路径在进入路由前直接返回 426。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.errors import ErrorCode
from app.logging_config import request_id_var
from app.models.errors import ErrorDetail, ErrorEnvelope


@dataclass(frozen=True)
class DeprecatedPath:
    """已弃用但仍在服务的路径；时间必须是 UTC aware。"""

    deprecated_at: datetime
    sunset_at: datetime


DEPRECATED_PATHS: dict[str, DeprecatedPath] = {}
RETIRED_PATHS: dict[str, str] = {}  # path -> upgrade_url


class DeprecationMiddleware(BaseHTTPMiddleware):
    """给弃用路径加日期头，对退役路径返回 426 和升级指引。"""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        upgrade_url = RETIRED_PATHS.get(path)
        if upgrade_url is not None:
            envelope = ErrorEnvelope(
                error=ErrorDetail(
                    code=ErrorCode.ENDPOINT_RETIRED,
                    message=f"endpoint retired; upgrade to {upgrade_url}",
                    request_id=request_id_var.get(),
                    upgrade_url=upgrade_url,
                )
            )
            return JSONResponse(
                status_code=426,
                content=envelope.model_dump(mode="json"),
            )

        response = await call_next(request)
        deprecated = DEPRECATED_PATHS.get(path)
        if deprecated is not None:
            response.headers["Deprecation"] = f"@{int(deprecated.deprecated_at.timestamp())}"
            response.headers["Sunset"] = format_datetime(deprecated.sunset_at, usegmt=True)
        return response
