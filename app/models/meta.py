"""机器可读契约的数据模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ParamSpec(BaseModel):
    """某个端点接受的一个 query 参数。"""

    name: str
    required: bool = False
    required_when: str | None = None
    enum: list[str] | None = None


class EndpointSpec(BaseModel):
    """一个端点及其参数清单。"""

    path: str
    params: list[ParamSpec] = Field(default_factory=list)


class ApiMetaResponse(BaseModel):
    """交给客户端的契约清单：有哪些端点、哪些取值合法。"""

    api_version: int
    service_version: str
    endpoints: list[EndpointSpec]
