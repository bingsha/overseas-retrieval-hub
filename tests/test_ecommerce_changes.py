"""变更检测测试：只比较价格与促销，浮点按分对齐，无变化返回 None。"""

from __future__ import annotations

from datetime import UTC, datetime

from app.models.ecommerce import EcommerceSnapshot
from app.services.ecommerce_changes import detect_change

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def snapshot(
    *,
    page_price: float | None = 29.99,
    promo_type: str = "none",
    promo_text: str | None = None,
) -> EcommerceSnapshot:
    return EcommerceSnapshot(
        asin="B0EXAMPLE1",
        title="Example Widget",
        list_price=39.99,
        page_price=page_price,
        currency="USD",
        promo_type=promo_type,
        promo_text=promo_text,
        field_status={"page_price": "ok"},
        captured_at=NOW,
        fetched_at=NOW,
        source_url="https://www.amazon.com/dp/B0EXAMPLE1",
    )


def test_identical_snapshots_produce_no_change() -> None:
    assert detect_change(snapshot(), snapshot()) is None


def test_float_representation_noise_is_not_a_change() -> None:
    assert (
        detect_change(snapshot(page_price=29.99), snapshot(page_price=29.990000000000002)) is None
    )


def test_price_drop_detected() -> None:
    change = detect_change(snapshot(page_price=29.99), snapshot(page_price=24.99))

    assert change is not None
    assert change.fields == ("page_price",)
    assert change.previous.page_price == 29.99
    assert change.current.page_price == 24.99


def test_promo_text_change_detected() -> None:
    change = detect_change(
        snapshot(promo_type="coupon", promo_text="Save 10% with coupon"),
        snapshot(promo_type="coupon", promo_text="Save 15% with coupon"),
    )

    assert change is not None
    assert change.fields == ("promo_text",)


def test_promo_type_change_detected() -> None:
    change = detect_change(
        snapshot(promo_type="none"),
        snapshot(promo_type="lightning", promo_text="Lightning Deal"),
    )

    assert change is not None
    assert "promo_type" in change.fields
    assert "promo_text" in change.fields


def test_missing_price_transition_detected() -> None:
    change = detect_change(snapshot(page_price=None), snapshot(page_price=19.99))

    assert change is not None
    assert change.fields == ("page_price",)


def test_multiple_field_change_lists_all_fields() -> None:
    change = detect_change(
        snapshot(page_price=29.99, promo_type="none"),
        snapshot(page_price=24.99, promo_type="coupon", promo_text="Save 5% with coupon"),
    )

    assert change is not None
    assert change.fields == ("page_price", "promo_type", "promo_text")
