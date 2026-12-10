"""Amazon 公开页解析器测试：多信号抽取链、缺失标注与促销估算。

解析器是纯函数，不联网；HTML 片段仿造 Amazon 商品页通用结构（不按 ASIN 定制）。
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.adapters.amazon_parse import page_asin_signals, parse_product_page

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
ASIN = "B0EXAMPLE1"
SOURCE_URL = "https://www.amazon.com/dp/B0EXAMPLE1"


def _parse(html: str) -> object:
    return parse_product_page(
        html,
        asin=ASIN,
        source_url=SOURCE_URL,
        captured_at=NOW,
        fetched_at=NOW,
    )


JSONLD_PRICE = (
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
    '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"USD"}}'
    "</script>"
)
DOM_PRICE = (
    '<span id="productTitle">Example Widget</span>'
    '<span class="a-price a-text-price"><span class="a-offscreen">$39.99</span></span>'
    '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
)


def test_jsonld_only_page() -> None:
    snapshot = _parse(JSONLD_PRICE)

    assert snapshot.asin == ASIN
    assert snapshot.source_url == SOURCE_URL
    assert snapshot.title == "Example Widget"
    assert snapshot.page_price == 29.99
    assert snapshot.currency == "USD"
    assert snapshot.field_status["page_price"] == "ok"
    # 无划线价与促销时按缺失/无促销处理。
    assert snapshot.list_price is None
    assert snapshot.promo_type == "none"
    assert snapshot.estimated_final_price is None


def test_dom_only_page() -> None:
    snapshot = _parse(f"<html><body>{DOM_PRICE}</body></html>")

    assert snapshot.title == "Example Widget"
    assert snapshot.list_price == 39.99
    assert snapshot.page_price == 29.99
    assert snapshot.currency == "USD"
    assert snapshot.field_status["list_price"] == "ok"


def test_conflicting_signals_prefer_jsonld_and_mark_partial() -> None:
    dom_conflict = (
        '<span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">$24.99</span></span>'
    )
    snapshot = _parse(f"{JSONLD_PRICE}<html><body>{dom_conflict}</body></html>")

    assert snapshot.page_price == 29.99
    assert snapshot.field_status["page_price"] == "partial"


def test_missing_price_is_null_and_marked_missing() -> None:
    html = '<html><body><span id="productTitle">Example Widget</span></body></html>'
    snapshot = _parse(html)

    assert snapshot.page_price is None
    assert snapshot.list_price is None
    assert snapshot.estimated_final_price is None
    assert snapshot.field_status["page_price"] == "missing"
    assert snapshot.field_status["list_price"] == "missing"


def test_empty_html_all_missing() -> None:
    snapshot = _parse("<html><body>unavailable</body></html>")

    assert snapshot.title is None
    assert snapshot.page_price is None
    assert snapshot.field_status["title"] == "missing"
    assert snapshot.field_status["page_price"] == "missing"
    assert snapshot.package_count == 1


def test_percent_coupon_estimates_final_price() -> None:
    html = f'{JSONLD_PRICE}<div class="promo">Save 10% with coupon. <span>Terms apply</span></div>'
    snapshot = _parse(html)

    assert snapshot.promo_type == "coupon"
    assert snapshot.promo_text is not None
    assert "Save 10% with coupon" in snapshot.promo_text
    assert snapshot.estimated_final_price == 26.99


def test_absolute_coupon_estimates_final_price() -> None:
    html = f"{JSONLD_PRICE}<div class='promo'>Apply $5.00 coupon. Terms apply.</div>"
    snapshot = _parse(html)

    assert snapshot.promo_type == "coupon"
    assert snapshot.estimated_final_price == 24.99


def test_lightning_deal_detected() -> None:
    html = f'{JSONLD_PRICE}<div id="dealBadge">Lightning Deal</div>'
    snapshot = _parse(html)

    assert snapshot.promo_type == "lightning"
    assert snapshot.promo_text == "Lightning Deal"


def test_multi_pack_counted_without_unit_inference() -> None:
    html = (
        '<span id="productTitle">Example Batteries 3-Pack, Alkaline</span>'
        '<span class="a-price"><span class="a-offscreen">$14.99</span></span>'
    )
    snapshot = _parse(html)

    assert snapshot.package_count == 3
    assert snapshot.page_price == 14.99  # 整包价，不做单价比推断


def test_unclassifiable_promo_marked_unknown() -> None:
    html = f'{JSONLD_PRICE}<div class="promo">Special offer available</div>'
    snapshot = _parse(html)

    assert snapshot.promo_type == "unknown"
    assert snapshot.estimated_final_price is None


def test_non_dollar_currency_from_jsonld() -> None:
    jsonld = JSONLD_PRICE.replace('"priceCurrency":"USD"', '"priceCurrency":"GBP"').replace(
        "29.99", "24.50"
    )
    snapshot = _parse(jsonld)

    assert snapshot.currency == "GBP"
    assert snapshot.page_price == 24.5


def test_navigation_deals_text_is_not_a_promotion() -> None:
    """导航「Today's Deals」不能被误判为促销。"""
    html = (
        f"{JSONLD_PRICE}"
        '<html><body><div id="nav-xshop"><a href="/deals">Today\'s Deals</a>'
        '<a href="/gp/goldbox">Deal of the Day</a></div>'
        '<span id="productTitle">Example Widget</span></body></html>'
    )
    snapshot = _parse(html)

    assert snapshot.promo_type == "none"
    assert snapshot.promo_text is None
    assert snapshot.field_status["promo_type"] == "ok"


def test_promo_container_text_inside_nav_is_ignored() -> None:
    html = (
        f"{JSONLD_PRICE}"
        '<html><body><div class="nav-deals"><span>Special offer</span></div>'
        '<span id="productTitle">Example Widget</span></body></html>'
    )
    snapshot = _parse(html)

    assert snapshot.promo_type == "none"


def test_package_count_from_feature_bullets() -> None:
    html = (
        '<span id="productTitle">Example Batteries</span>'
        '<div id="feature-bullets"><ul><li>Value 3-Pack bundle</li></ul></div>'
        '<span class="a-price"><span class="a-offscreen">$14.99</span></span>'
    )
    snapshot = _parse(html)

    assert snapshot.package_count == 3
    assert snapshot.page_price == 14.99


def test_availability_in_stock_when_usd_price_parsed() -> None:
    snapshot = _parse(f"<html><body>{DOM_PRICE}</body></html>")

    assert snapshot.availability == "in_stock"


def test_availability_unknown_when_page_has_no_price() -> None:
    html = '<html><body><span id="productTitle">Example Widget</span></body></html>'

    snapshot = _parse(html)

    assert snapshot.availability == "unknown"


def test_cny_currency_code_detected_from_jsonld() -> None:
    jsonld = (
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
        '"offers":{"@type":"Offer","price":"66.59","priceCurrency":"CNY"}}'
        "</script>"
    )
    snapshot = _parse(jsonld)

    assert snapshot.page_price == 66.59
    assert snapshot.currency == "CNY"
    assert snapshot.availability == "unknown"


def test_currency_code_is_normalised_to_uppercase() -> None:
    jsonld = (
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
        '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"usd"}}'
        "</script>"
    )
    snapshot = _parse(jsonld)

    assert snapshot.currency == "USD"
    assert snapshot.availability == "in_stock"


def test_conflicting_currency_signals_marked_partial() -> None:
    html = (
        f"{JSONLD_PRICE}"
        '<span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">¥66.59</span></span>'
    )
    snapshot = _parse(html)

    assert snapshot.currency == "USD"
    assert snapshot.field_status["currency"] == "partial"


def test_cny_symbol_detected_from_dom_price() -> None:
    html = (
        '<html><body><span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">¥66.59</span></span></body></html>'
    )
    snapshot = _parse(html)

    assert snapshot.page_price == 66.59
    assert snapshot.currency == "CNY"


def test_currency_code_prefix_in_dom_price_text_is_parsed() -> None:
    html = (
        '<html><body><span id="productTitle">Example Widget</span>'
        '<span class="a-price"><span class="a-offscreen">CNY 66.59</span></span></body></html>'
    )
    snapshot = _parse(html)

    assert snapshot.page_price == 66.59
    assert snapshot.currency == "CNY"


def test_page_asin_signals_from_hidden_input_and_canonical() -> None:
    html = (
        '<input type="hidden" id="ASIN" name="ASIN" value="b0example1">'
        '<link rel="canonical" href="https://www.amazon.com/Example-Widget/dp/B0EXAMPLE1">'
    )

    assert page_asin_signals(html) == [ASIN]


def test_page_asin_signals_empty_when_no_signal_present() -> None:
    assert page_asin_signals('<html><body><span id="productTitle">x</span></body></html>') == []
