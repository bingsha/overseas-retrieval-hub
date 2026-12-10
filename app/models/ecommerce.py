"""Pydantic models for e-commerce snapshots.

字段契约见 ``docs/ecommerce-monitoring.md`` 第 3 节：价格缺失一律 ``None``，
健康度逐字段记入 ``field_status``，禁止猜测默认值。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Marketplace = Literal["amazon_us"]
PromoType = Literal["coupon", "deal", "lightning", "prime_only", "none", "unknown"]
FieldHealth = Literal["ok", "partial", "missing"]
Availability = Literal["in_stock", "ship_blocked", "unknown"]


class EcommerceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketplace: Marketplace = "amazon_us"
    asin: str
    title: str | None = None
    list_price: float | None = None
    page_price: float | None = None
    currency: str | None = None
    package_count: int = 1
    promo_type: PromoType = "none"
    promo_text: str | None = None
    estimated_final_price: float | None = None
    # 可售性：默认 unknown 保证旧缓存与旧通知 payload 仍可反序列化。
    availability: Availability = "unknown"
    field_status: dict[str, FieldHealth] = Field(default_factory=dict)
    captured_at: datetime
    fetched_at: datetime
    source: Literal["amazon_page"] = "amazon_page"
    source_url: str
    cached: bool = False
    stale: bool = False


class EcommerceSearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["amazon_page"] = "amazon_page"
    marketplace: Marketplace = "amazon_us"
    asin: str
    refresh: bool = False


class EcommerceSourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None


class EcommerceSearchResponse(BaseModel):
    query: EcommerceSearchQuery
    results: list[EcommerceSnapshot]
    sources: list[EcommerceSourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> EcommerceSearchResponse:
        """Flag every snapshot with how it was served."""
        for result in self.results:
            result.cached = cached
            result.stale = stale
        return self


class EcommerceListingQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["amazon_page"] = "amazon_page"
    marketplace: Marketplace = "amazon_us"
    asin: str
    refresh: bool = False


class VariantOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asin: str
    values: dict[str, str] = Field(default_factory=dict)


class VariantMatrix(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimensions: list[str] = Field(default_factory=list)
    variants: list[VariantOption] = Field(default_factory=list)
    variant_count: int = 0
    source_url: str
    fetched_at: datetime
    cached: bool = False
    stale: bool = False


class EcommerceListingResponse(BaseModel):
    query: EcommerceListingQuery
    results: list[VariantMatrix]
    sources: list[EcommerceSourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None

    def mark_cached(self, *, cached: bool, stale: bool = False) -> EcommerceListingResponse:
        for result in self.results:
            result.cached = cached
            result.stale = stale
        return self
