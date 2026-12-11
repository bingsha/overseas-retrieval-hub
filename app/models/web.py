"""Pydantic models for general web search and page fetching.

设计约束见 ``docs/architecture.md`` 第 3、6、7 节：

- 搜索结果只承诺“发现层”字段，不伪造结构化真值；
- 抓取结果必须带 ``source_url``、``fetched_at``、``content_hash`` 与截断标记；
- 缓存命中、过期回退分别用 ``cached`` / ``stale`` 表达，不能把缓存冒充实时。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WebProvider = Literal["auto", "searxng", "deepseek"]
# 搜索结果只可能来自真实上游；auto 只是编排语义，不是结果来源。
ResultSource = Literal["searxng", "deepseek"]


class WebSearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: WebProvider = "searxng"
    query: str
    language: str | None = None
    limit: int = 10
    # 语言限定是否生效：未传 language 为 None；deepseek 因 128 字符上限
    # 省略 lang: 算子时为 False；正常附加（或 searxng 直接透传）为 True。
    language_applied: bool | None = None
    question: str | None = None


class WebResultMetadata(BaseModel):
    """保留上游的排序与来源信号，避免把发现层结果当权威数据。"""

    model_config = ConfigDict(extra="forbid")

    engine: str | None = None
    engines: list[str] = Field(default_factory=list)
    score: float | None = None
    authority: int | None = None
    rerank_score: float | None = None
    site_name: str | None = None


class WebSearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: ResultSource
    title: str
    url: str
    snippet: str | None = None
    summary: str | None = None
    published_at: datetime | None = None
    source_url: str
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    metadata: WebResultMetadata = Field(default_factory=WebResultMetadata)


class WebSourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None


class WebSearchResponse(BaseModel):
    query: WebSearchQuery
    results: list[WebSearchResult]
    sources: list[WebSourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> WebSearchResponse:
        """Flag every result with how it was served."""
        for result in self.results:
            result.cached = cached
            result.stale = stale
        return self


class FetchResponse(BaseModel):
    """单页抓取结果：正文、元数据与质量状态在同一个信封里。"""

    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    status: int
    title: str | None = None
    text: str
    text_chars: int
    content_hash: str
    content_type: str | None = None
    canonical_url: str | None = None
    description: str | None = None
    published_at: datetime | None = None
    truncated: bool = False
    source: Literal["http"] = "http"
    source_url: str
    fetched_at: datetime
    cached: bool = False
    stale: bool = False
    sources: list[WebSourceStatus] = Field(default_factory=list)
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> FetchResponse:
        self.cached = cached
        self.stale = stale
        return self
