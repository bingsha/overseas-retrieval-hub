"""飞书卡片构造测试：变更、无数据与每日汇总三类的关键内容。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

from app.models.ecommerce import EcommerceSnapshot
from app.services.ecommerce_changes import PriceChange
from app.services.ecommerce_notify import (
    build_change_card,
    build_daily_summary_card,
    build_no_data_card,
)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def snapshot(
    *,
    asin: str = "B0EXAMPLE1",
    title: str | None = "Example Widget",
    list_price: float | None = 39.99,
    page_price: float | None = 29.99,
    promo_type: str = "none",
    promo_text: str | None = None,
    estimated: float | None = None,
) -> EcommerceSnapshot:
    return EcommerceSnapshot(
        asin=asin,
        title=title,
        list_price=list_price,
        page_price=page_price,
        currency="USD",
        promo_type=promo_type,
        promo_text=promo_text,
        estimated_final_price=estimated,
        field_status={"page_price": "ok"},
        captured_at=NOW,
        fetched_at=NOW,
        source_url=f"https://www.amazon.com/dp/{asin}",
    )


def _content(card: dict) -> str:
    return json.dumps(card, ensure_ascii=False)


def test_change_card_shows_old_and_new_price() -> None:
    previous = snapshot(page_price=29.99)
    current = snapshot(page_price=24.99)
    change = PriceChange(previous=previous, current=current, fields=("page_price",))

    card = build_change_card(current, change)
    content = _content(card)

    assert "B0EXAMPLE1" in content
    assert "29.99" in content
    assert "24.99" in content
    assert "https://www.amazon.com/dp/B0EXAMPLE1" in content


def test_change_card_shows_promo_transition() -> None:
    previous = snapshot(promo_type="none", promo_text=None)
    current = snapshot(promo_type="coupon", promo_text="Save 10% with coupon")
    change = PriceChange(
        previous=previous,
        current=current,
        fields=("promo_type", "promo_text"),
    )

    card = build_change_card(current, change)
    content = _content(card)

    assert "Save 10% with coupon" in content
    assert "coupon" in content


def test_change_card_shows_promo_type_change_when_text_is_unchanged() -> None:
    previous = snapshot(promo_type="deal", promo_text="47% off")
    current = snapshot(promo_type="coupon", promo_text="47% off")
    card = build_change_card(
        current,
        PriceChange(previous=previous, current=current, fields=("promo_type",)),
    )
    content = _content(card)

    assert "促销类型" in content
    assert "deal" in content
    assert "coupon" in content


def test_no_data_card_states_missing_data() -> None:
    card = build_no_data_card("amazon_us", "B0EXAMPLE1", "upstream 503")
    content = _content(card)

    assert "B0EXAMPLE1" in content
    assert "无数据" in content
    assert "upstream 503" in content


def test_summary_card_lists_each_item() -> None:
    snapshots = [
        snapshot(asin="B0EXAMPLE1", page_price=29.99),
        snapshot(
            asin="B0EXAMPLE2",
            title="Second Widget",
            list_price=None,
            page_price=None,
            promo_type="coupon",
            promo_text="Save 10% with coupon",
            estimated=26.99,
        ),
    ]

    card = build_daily_summary_card(snapshots, day=date(2026, 12, 7))
    content = _content(card)

    assert "Example Widget" in content
    assert "Second Widget" in content
    assert "29.99" in content
    assert "Save 10% with coupon" in content
    assert "26.99" in content
    assert "/dp/B0EXAMPLE2" in content
    assert "2026-12-07" in content


def test_summary_card_handles_missing_prices() -> None:
    card = build_daily_summary_card([snapshot(page_price=None)], day=date(2026, 12, 7))

    content = _content(card)
    assert "Example Widget" in content
    assert "价格缺失" in content


def test_summary_card_for_empty_day() -> None:
    card = build_daily_summary_card([], day=date(2026, 12, 7))

    assert "无数据" in _content(card)


def test_summary_card_includes_failed_items() -> None:
    card = build_daily_summary_card(
        [snapshot(asin="B0EXAMPLE1", page_price=29.99)],
        day=date(2026, 12, 7),
        failures=[("B0MISSING1", "upstream 503")],
    )
    content = _content(card)

    assert "B0MISSING1" in content
    assert "无数据" in content
    assert "upstream 503" in content
    assert "Example Widget" in content


def test_summary_card_with_only_failures() -> None:
    card = build_daily_summary_card(
        [], day=date(2026, 12, 7), failures=[("B0MISSING1", "empty snapshot")]
    )
    content = _content(card)

    assert "B0MISSING1" in content
    assert "无数据" in content


def test_summary_card_uses_two_column_blocks_per_item() -> None:
    """每个商品一个左右分栏块：长标题在左列换行，不挤占右侧价格列。"""
    card = build_daily_summary_card(
        [
            snapshot(asin="B0EXAMPLE1"),
            snapshot(asin="B0EXAMPLE2", title="Second Widget"),
        ],
        day=date(2026, 12, 7),
    )

    rows = [element for element in card["elements"] if element["tag"] == "column_set"]
    assert len(rows) == 2
    # 窄屏改用上下堆叠，避免 3:2 分栏把标题压成多行。
    assert rows[0]["flex_mode"] == "stretch"
    left, right = rows[0]["columns"]
    assert left["width"] == "weighted"
    assert left["weight"] == 3
    assert right["weight"] == 2
    assert right["elements"][0]["text_align"] == "right"
    assert " | " not in _content(card)


def test_summary_card_counts_success_and_failures() -> None:
    card = build_daily_summary_card(
        [snapshot()],
        day=date(2026, 12, 7),
        failures=[("B0MISSING1", "upstream 503")],
    )
    content = _content(card)

    assert "件商品" in content
    assert "件异常" in content


def test_summary_card_truncates_long_title_promo_and_reason() -> None:
    card = build_daily_summary_card(
        [snapshot(title="T" * 120, promo_type="deal", promo_text="P" * 120)],
        day=date(2026, 12, 7),
        failures=[("B0MISSING1", "R" * 120)],
    )
    content = _content(card)

    assert "T" * 120 not in content
    assert "P" * 120 not in content
    assert "R" * 120 not in content
    assert "…" in content


def test_summary_card_escapes_markdown_special_characters() -> None:
    """商品标题里的 markdown 字符必须转义，否则会破坏卡片排版。"""
    card = build_daily_summary_card(
        [snapshot(asin="B0*X", title="Deal *50%* ~ <b>[x]</b>")],
        day=date(2026, 12, 7),
    )
    content = _content(card)

    assert "<b>" not in content
    assert "*50%*" not in content
    assert "&#42;50%" in content
    assert "B0&#42;X" in content
    assert "&#126;" in content
    assert "&sim;" not in content


def test_change_card_uses_direction_color_and_action_button() -> None:
    dropped = snapshot(page_price=24.99)
    drop_card = build_change_card(
        dropped,
        PriceChange(previous=snapshot(page_price=29.99), current=dropped, fields=("page_price",)),
    )
    assert drop_card["header"]["template"] == "green"
    assert any(element["tag"] == "action" for element in drop_card["elements"])

    raised = snapshot(page_price=34.99)
    raise_card = build_change_card(
        raised,
        PriceChange(previous=snapshot(page_price=29.99), current=raised, fields=("page_price",)),
    )
    assert raise_card["header"]["template"] == "red"


def test_change_card_handles_price_disappearing() -> None:
    previous = snapshot(page_price=29.99)
    current = snapshot(page_price=None)
    card = build_change_card(
        current, PriceChange(previous=previous, current=current, fields=("page_price",))
    )
    content = _content(card)

    assert "价格缺失" in content


def test_change_card_handles_price_appearing() -> None:
    previous = snapshot(page_price=None)
    current = snapshot(page_price=19.99)
    card = build_change_card(
        current, PriceChange(previous=previous, current=current, fields=("page_price",))
    )
    content = _content(card)

    assert "价格：<font color='grey'>无</font>" in content
    assert "$19.99" in content


def test_change_card_avoids_duplicate_promo_text_after_truncation() -> None:
    previous = snapshot(promo_type="deal", promo_text="A" * 32 + "X")
    current = snapshot(promo_type="deal", promo_text="A" * 32 + "Y")
    card = build_change_card(
        current,
        PriceChange(previous=previous, current=current, fields=("promo_text",)),
    )
    content = _content(card)

    assert "文案有更新" in content
    assert "促销类型" not in content


def test_change_card_handles_zero_previous_price() -> None:
    previous = snapshot(page_price=0.0)
    current = snapshot(page_price=5.0)
    card = build_change_card(
        current, PriceChange(previous=previous, current=current, fields=("page_price",))
    )
    content = _content(card)

    assert "$0.00" in content
    assert "$5.00" in content


def test_change_card_includes_fetched_at() -> None:
    previous = snapshot(page_price=29.99)
    current = snapshot(page_price=24.99)
    card = build_change_card(
        current, PriceChange(previous=previous, current=current, fields=("page_price",))
    )

    assert "2026-12-07 09:00" in _content(card)


def test_no_data_card_offers_retry_context() -> None:
    card = build_no_data_card("amazon_us", "B0EXAMPLE1", "upstream 503")

    assert card["header"]["template"] == "red"
    assert "下次运行" in _content(card)
