"""/v1 契约的机器可读声明。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app import __version__
from app.api.deps import enforce_rate_limit, require_token
from app.api.routes.ecommerce import SUPPORTED_MARKETPLACES
from app.api.routes.ecommerce import SUPPORTED_PROVIDERS as ECOMMERCE_PROVIDERS
from app.api.routes.oss import GITHUB_KINDS
from app.api.routes.oss import SUPPORTED_PROVIDERS as OSS_PROVIDERS
from app.api.routes.scholar import SUPPORTED_PROVIDERS as SCHOLAR_PROVIDERS
from app.api.routes.web import SUPPORTED_PROVIDERS as WEB_PROVIDERS
from app.models.meta import ApiMetaResponse, EndpointSpec, ParamSpec

# 契约版本与服务版本解耦：仅在客户端需要感知的变更（S2 弃用/语义变化、S3）
# 时递增；纯增量（新增端点、可选参数、响应字段）不递增，路径前缀保持 /v1。
API_VERSION = 1

router = APIRouter(
    tags=["meta"],
    dependencies=[Depends(require_token), Depends(enforce_rate_limit)],
)

_OSS_PARAMS = [
    ParamSpec(name="provider", enum=sorted(OSS_PROVIDERS)),
    ParamSpec(name="kind", enum=sorted(GITHUB_KINDS)),
    ParamSpec(name="repository", required_when="provider=github"),
    ParamSpec(name="ecosystem", required_when="provider=osv 或 deps.dev"),
    ParamSpec(name="package", required_when="provider=osv 或 deps.dev"),
    ParamSpec(name="version", required_when="provider=deps.dev"),
    ParamSpec(name="commit_sha", required_when="kind=code"),
    ParamSpec(name="path", required_when="kind=code"),
    ParamSpec(name="limit"),
]

_SCHOLAR_PARAMS = [
    ParamSpec(name="provider", enum=sorted(SCHOLAR_PROVIDERS)),
    ParamSpec(name="query", required=True),
    ParamSpec(name="open_access_only"),
    ParamSpec(name="limit"),
]

_ECOMMERCE_PARAMS = [
    ParamSpec(name="provider", enum=sorted(ECOMMERCE_PROVIDERS)),
    ParamSpec(name="marketplace", enum=sorted(SUPPORTED_MARKETPLACES)),
    ParamSpec(name="asin", required=True),
    ParamSpec(name="refresh"),
]

_WEB_SEARCH_PARAMS = [
    ParamSpec(name="provider", enum=sorted(WEB_PROVIDERS)),
    ParamSpec(name="query", required=True),
    ParamSpec(name="language"),
    ParamSpec(name="question", required_when="provider=deepseek（可选）"),
    ParamSpec(name="limit"),
]

_FETCH_PARAMS = [
    ParamSpec(name="url", required=True),
]


@router.get(
    "/v1/meta",
    response_model=ApiMetaResponse,
    summary="Machine-readable API contract",
)
async def api_meta() -> ApiMetaResponse:
    """声明当前 /v1 的端点、参数与枚举，供客户端核对而不是凭记忆拼 URL。"""
    return ApiMetaResponse(
        api_version=API_VERSION,
        service_version=__version__,
        endpoints=[
            EndpointSpec(path="/v1/health"),
            EndpointSpec(path="/v1/egress"),
            EndpointSpec(path="/v1/oss/search", params=_OSS_PARAMS),
            EndpointSpec(path="/v1/scholar/search", params=_SCHOLAR_PARAMS),
            EndpointSpec(path="/v1/ecommerce/search", params=_ECOMMERCE_PARAMS),
            EndpointSpec(path="/v1/ecommerce/listing", params=_ECOMMERCE_PARAMS),
            EndpointSpec(path="/v1/web/search", params=_WEB_SEARCH_PARAMS),
            EndpointSpec(path="/v1/fetch", params=_FETCH_PARAMS),
        ],
    )
