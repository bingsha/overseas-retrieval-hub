"""Change detection between two price snapshots.

只比较 ``page_price`` / ``promo_type`` / ``promo_text``（设计文档 §4.2）。
价格按分对齐，避免浮点表示噪声触发误告警。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.models.ecommerce import EcommerceSnapshot


@dataclass(frozen=True)
class PriceChange:
    previous: EcommerceSnapshot
    current: EcommerceSnapshot
    fields: tuple[str, ...]


def detect_change(
    previous: EcommerceSnapshot,
    current: EcommerceSnapshot,
) -> PriceChange | None:
    """Return the changed fields, or None when nothing tracked changed."""
    changed: list[str] = []
    if _price_key(previous.page_price) != _price_key(current.page_price):
        changed.append("page_price")
    if previous.promo_type != current.promo_type:
        changed.append("promo_type")
    if previous.promo_text != current.promo_text:
        changed.append("promo_text")
    if not changed:
        return None
    return PriceChange(previous=previous, current=current, fields=tuple(changed))


def _price_key(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal("0.01"))
