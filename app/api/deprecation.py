"""弃用与退役机制（RFC 9745 Deprecation、RFC 8594 Sunset）。

进程内登记表当前为空；发生 S2/S3 变更时登记具体路径即生效，不需要改路由代码。
退役判断在鉴权之前执行：token 已失效的老客户端也能拿到升级指引；426 用于契约
退役而非 HTTP 协议升级，升级地址同时放在 body.upgrade_url 与 Link 头。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.errors import ErrorCode
from app.logging_config import request_id_var
from app.models.errors import ErrorDetail, ErrorEnvelope


@dataclass(frozen=True)
class DeprecatedPath:
    """已弃用但仍在服务的路径；构造时校验并归一为 UTC。"""

    deprecated_at: datetime
    sunset_at: datetime

    def __post_init__(self) -> None:
        if self.deprecated_at.utcoffset() is None or self.sunset_at.utcoffset() is None:
            raise ValueError("deprecated_at and sunset_at must be timezone-aware (UTC)")
        object.__setattr__(self, "deprecated_at", self.deprecated_at.astimezone(UTC))
        object.__setattr__(self, "sunset_at", self.sunset_at.astimezone(UTC))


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
                headers={"Link": f'<{upgrade_url}>; rel="successor-version"'},
            )

        response = await call_next(request)
        deprecated = DEPRECATED_PATHS.get(path)
        if deprecated is not None:
            response.headers["Deprecation"] = f"@{int(deprecated.deprecated_at.timestamp())}"
            response.headers["Sunset"] = format_datetime(deprecated.sunset_at, usegmt=True)
        return response
