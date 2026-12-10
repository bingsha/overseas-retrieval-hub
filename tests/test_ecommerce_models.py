"""电商快照模型测试：字段契约、round-trip 与逐字段健康度。"""

from __future__ import annotations

from datetime import UTC, datetime

from app.models.ecommerce import EcommerceSearchResponse, EcommerceSnapshot

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _snapshot(**overrides: object) -> EcommerceSnapshot:
    base: dict[str, object] = {
        "asin": "B0EXAMPLE1",
        "title": "Example Product",
        "list_price": 39.99,
        "page_price": 29.99,
        "currency": "USD",
        "package_count": 1,
        "promo_type": "coupon",
        "promo_text": "Save 10% with coupon",
        "estimated_final_price": 26.99,
        "field_status": {"page_price": "ok"},
        "captured_at": NOW,
        "fetched_at": NOW,
        "source_url": "https://www.amazon.com/dp/B0EXAMPLE1",
    }
    base.update(overrides)
    return EcommerceSnapshot.model_validate(base)


def test_snapshot_defaults() -> None:
    snapshot = _snapshot()

    assert snapshot.marketplace == "amazon_us"
    assert snapshot.source == "amazon_page"
    assert snapshot.cached is False
    assert snapshot.stale is False
    assert snapshot.package_count == 1
    assert snapshot.availability == "unknown"


def test_snapshot_availability_roundtrip() -> None:
    snapshot = _snapshot(availability="in_stock")

    restored = EcommerceSnapshot.model_validate_json(snapshot.model_dump_json())

    assert restored.availability == "in_stock"


def test_legacy_payload_without_availability_still_validates() -> None:
    payload = _snapshot().model_dump_json()
    legacy = payload.replace(',"availability":"unknown"', "")

    restored = EcommerceSnapshot.model_validate_json(legacy)

    assert restored.availability == "unknown"


def test_snapshot_roundtrip() -> None:
    payload = _snapshot().model_dump_json()
    restored = EcommerceSnapshot.model_validate_json(payload)

    assert restored == _snapshot()


def test_missing_price_is_none_with_field_status() -> None:
    snapshot = _snapshot(
        list_price=None,
        page_price=None,
        estimated_final_price=None,
        promo_type="none",
        promo_text=None,
        field_status={"page_price": "missing", "list_price": "missing"},
    )

    assert snapshot.page_price is None
    assert snapshot.list_price is None
    assert snapshot.field_status["page_price"] == "missing"


def test_response_mark_cached_flags_all_results() -> None:
    response = EcommerceSearchResponse(
        query={"asin": "B0EXAMPLE1"},
        results=[_snapshot()],
        sources=[{"name": "amazon_page", "status": "ok"}],
    )

    flagged = response.mark_cached(cached=True, stale=True)

    assert flagged.results[0].cached is True
    assert flagged.results[0].stale is True
    assert flagged.degraded is False
