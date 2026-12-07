"""Pure Amazon product-page parser: JSON-LD → inline structured data → DOM fallback.

规则对全部 ASIN 统一（``docs/ecommerce-monitoring.md`` 第 6 节）：
多信号取一致者，冲突时优先结构化数据并标 ``partial``；拿不到的字段一律
``None`` + ``missing``，禁止猜测。本模块不联网、不依赖 ASIN。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from bs4 import BeautifulSoup

from app.models.ecommerce import EcommerceSnapshot, FieldHealth, PromoType

logger = logging.getLogger("app.adapters.amazon_parse")

_MONEY_RE = re.compile(r"^[$£€]?([\d,]+(?:\.\d+)?)$")
_COUPON_PERCENT_RE = re.compile(r"save\s+(\d{1,2})%\s+with\s+coupon", re.IGNORECASE)
_COUPON_ABSOLUTE_RE = re.compile(r"apply\s+\$([\d,.]+)\s+coupon", re.IGNORECASE)
_DEAL_PERCENT_RE = re.compile(r"(\d{1,2})%\s+off", re.IGNORECASE)
_PACK_RE = re.compile(r"(\d{1,2})[-\s]?pack\b", re.IGNORECASE)
_PACK_OF_RE = re.compile(r"pack\s+of\s+(\d{1,2})", re.IGNORECASE)
_LIGHTNING_RE = re.compile(r"lightning\s+deal", re.IGNORECASE)
_PRIME_ONLY_RE = re.compile(r"prime\s+(exclusive|only)", re.IGNORECASE)
_PROMO_HINT_RE = re.compile(r"coupon|promotion|special offer|save\s+\d|discount", re.IGNORECASE)
# 促销容器：只在页面里这些通用容器内做宽泛匹配，避免导航「Today's Deals」误判。
_PROMO_CONTAINER_HINTS = ("coupon", "deal", "promo", "promotion", "savings")
_PROMO_CONTAINER_EXCLUDES = ("nav", "footer", "masthead")
_PACKAGE_TEXT_CONTAINERS = ("productTitle", "feature-bullets")
_PROMO_TEXT_MAX_LENGTH = 200


@dataclass(frozen=True)
class _Signal:
    """One extraction candidate for a field, tagged by signal origin."""

    value: Any
    origin: Literal["jsonld", "dom"]


def parse_product_page(
    html: str,
    *,
    asin: str,
    source_url: str,
    captured_at: datetime,
    fetched_at: datetime,
) -> EcommerceSnapshot:
    """Parse a public Amazon product page into a unified snapshot."""
    soup = BeautifulSoup(html, "html.parser")
    jsonld = _jsonld_products(html)

    title = _merge_signals(_title_signals(jsonld, soup))
    page_price = _merge_signals(_page_price_signals(jsonld, soup))
    list_price = _merge_signals(_list_price_signals(jsonld, soup))
    currency = _merge_signals(_currency_signals(jsonld, soup))

    promo = _extract_promo(soup)
    package_count = _extract_package_count(soup)
    estimated = _estimate_final_price(page_price, promo)

    return EcommerceSnapshot(
        marketplace="amazon_us",
        asin=asin,
        title=title.value,
        list_price=list_price.value,
        page_price=page_price.value,
        currency=currency.value,
        package_count=package_count,
        promo_type=promo.promo_type,
        promo_text=promo.promo_text,
        estimated_final_price=estimated,
        field_status=_build_field_status(
            title=title,
            page_price=page_price,
            list_price=list_price,
            currency=currency,
            promo=promo,
        ),
        captured_at=captured_at,
        fetched_at=fetched_at,
        source_url=source_url,
    )


@dataclass(frozen=True)
class _Merged:
    value: Any
    status: FieldHealth


def _merge_signals(signals: list[_Signal]) -> _Merged:
    """Prefer structured data; disagreement marks the field ``partial``."""
    if not signals:
        return _Merged(None, "missing")
    primary = signals[0]
    if len(signals) == 1:
        return _Merged(primary.value, "ok")
    if any(signal.value != primary.value for signal in signals[1:]):
        return _Merged(primary.value, "partial")
    return _Merged(primary.value, "ok")


def _jsonld_products(html: str) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    for chunk in re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    ):
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            for candidate in _flatten_graph(node):
                if isinstance(candidate, dict) and _is_product(candidate):
                    products.append(candidate)
    return products


def _flatten_graph(node: Any) -> list[Any]:
    if not isinstance(node, dict):
        return [node]
    graph = node.get("@graph")
    if isinstance(graph, list):
        flattened: list[Any] = []
        for entry in graph:
            flattened.extend(_flatten_graph(entry))
        return flattened
    return [node]


def _is_product(node: dict[str, Any]) -> bool:
    node_type = node.get("@type")
    if isinstance(node_type, list):
        return any(item == "Product" for item in node_type)
    return node_type == "Product"


def _offer_dicts(product: dict[str, Any]) -> list[dict[str, Any]]:
    offers = product.get("offers")
    if isinstance(offers, list):
        return [item for item in offers if isinstance(item, dict)]
    if isinstance(offers, dict):
        return [offers]
    return []


def _decimal_or_none(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None


def _money_to_float(value: Any) -> float | None:
    """Normalise a price candidate; returns None for absent/unparsable input."""
    decimal = _decimal_or_none(value)
    if decimal is None or not decimal.is_finite() or decimal <= 0:
        return None
    return float(decimal)


def _dom_text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _offscreen_prices(soup: BeautifulSoup, *, exclude_strikethrough: bool) -> list[str]:
    texts: list[str] = []
    for price_span in soup.find_all("span", class_="a-price"):
        classes = price_span.get("class") or []
        if exclude_strikethrough and "a-text-price" in classes:
            continue
        offscreen = price_span.find("span", class_="a-offscreen")
        text = _dom_text(offscreen.get_text()) if offscreen else None
        if text:
            texts.append(text)
    return texts


def _parse_money_text(text: str) -> float | None:
    match = _MONEY_RE.match(text.strip())
    if match is None:
        return None
    return _money_to_float(match.group(1))


def _currency_from_symbol(text: str) -> str | None:
    if text.startswith("$"):
        return "USD"
    if text.startswith("£"):
        return "GBP"
    if text.startswith("€"):
        return "EUR"
    return None


def _title_signals(jsonld: list[dict[str, Any]], soup: BeautifulSoup) -> list[_Signal]:
    signals: list[_Signal] = []
    for product in jsonld:
        name = _dom_text(product.get("name"))
        if name:
            signals.append(_Signal(name, "jsonld"))
    node = soup.find(id="productTitle")
    text = _dom_text(node.get_text()) if node else None
    if text:
        signals.append(_Signal(text, "dom"))
    return signals


def _page_price_signals(jsonld: list[dict[str, Any]], soup: BeautifulSoup) -> list[_Signal]:
    signals: list[_Signal] = []
    for product in jsonld:
        for offer in _offer_dicts(product):
            price = _money_to_float(offer.get("price"))
            if price is None:
                price = _money_to_float(offer.get("lowPrice"))
            if price is not None:
                signals.append(_Signal(price, "jsonld"))
    for text in _offscreen_prices(soup, exclude_strikethrough=True):
        price = _parse_money_text(text)
        if price is not None:
            signals.append(_Signal(price, "dom"))
            break
    return signals


def _list_price_signals(jsonld: list[dict[str, Any]], soup: BeautifulSoup) -> list[_Signal]:
    signals: list[_Signal] = []
    # 划线价：a-price 且带 a-text-price（strikethrough）结构。
    for price_span in soup.find_all("span", class_="a-price"):
        if "a-text-price" not in (price_span.get("class") or []):
            continue
        offscreen = price_span.find("span", class_="a-offscreen")
        text = _dom_text(offscreen.get_text()) if offscreen else None
        if text is None:
            continue
        price = _parse_money_text(text)
        if price is not None:
            signals.append(_Signal(price, "dom"))
            break
    return signals


def _currency_signals(jsonld: list[dict[str, Any]], soup: BeautifulSoup) -> list[_Signal]:
    signals: list[_Signal] = []
    for product in jsonld:
        for offer in _offer_dicts(product):
            value = _dom_text(offer.get("priceCurrency"))
            if value:
                signals.append(_Signal(value, "jsonld"))
    for text in _offscreen_prices(soup, exclude_strikethrough=True):
        currency = _currency_from_symbol(text)
        if currency is not None:
            signals.append(_Signal(currency, "dom"))
            break
    return signals


@dataclass(frozen=True)
class _Promo:
    promo_type: PromoType
    promo_text: str | None


def _extract_promo(soup: BeautifulSoup) -> _Promo:
    """强模式全文匹配；宽泛的促销词只在促销容器内认，避免导航文案误判。"""
    texts = [text.strip() for text in soup.stripped_strings]
    for pattern, promo_type in (
        (_COUPON_PERCENT_RE, "coupon"),
        (_COUPON_ABSOLUTE_RE, "coupon"),
        (_LIGHTNING_RE, "lightning"),
        (_PRIME_ONLY_RE, "prime_only"),
        (_DEAL_PERCENT_RE, "deal"),
    ):
        for text in texts:
            if pattern.search(text):
                return _Promo(promo_type, text[:_PROMO_TEXT_MAX_LENGTH])
    for text in _promo_container_texts(soup):
        if _PROMO_HINT_RE.search(text):
            return _Promo("unknown", text[:_PROMO_TEXT_MAX_LENGTH])
    return _Promo("none", None)


def _is_promo_container(tag: object) -> bool:
    getter = getattr(tag, "get", None)
    if getter is None:
        return False
    raw = " ".join([*_attr_list(getter("class")), str(getter("id") or "")]).lower()
    if not raw:
        return False
    if any(word in raw for word in _PROMO_CONTAINER_EXCLUDES):
        return False
    return any(word in raw for word in _PROMO_CONTAINER_HINTS)


def _attr_list(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _promo_container_texts(soup: BeautifulSoup) -> list[str]:
    texts: list[str] = []
    seen: set[str] = set()
    for tag in soup.find_all(True):
        if not _is_promo_container(tag):
            continue
        for text in tag.stripped_strings:
            normalised = text.strip()
            if normalised and normalised not in seen:
                seen.add(normalised)
                texts.append(normalised)
    return texts


def _extract_package_count(soup: BeautifulSoup) -> int:
    """从标题与要点（通用容器）取件数；只记录件数，不做单价比推断。"""
    for node_id in _PACKAGE_TEXT_CONTAINERS:
        node = soup.find(id=node_id)
        if node is None:
            continue
        text = _dom_text(node.get_text(" "))
        if not text:
            continue
        for pattern in (_PACK_RE, _PACK_OF_RE):
            match = pattern.search(text)
            if match:
                return int(match.group(1))
    return 1


def _estimate_final_price(page_price: _Merged, promo: _Promo) -> float | None:
    price = page_price.value
    if price is None or promo.promo_type not in {"coupon", "deal"}:
        return None
    percent = _coupon_percent(promo.promo_text)
    if percent is not None:
        return _round_price(price * (1 - percent / 100))
    absolute = _coupon_absolute(promo.promo_text)
    if absolute is not None:
        return _round_price(max(Decimal(str(price)) - absolute, Decimal(0)))
    return None


def _coupon_percent(text: str | None) -> float | None:
    if not text:
        return None
    match = _COUPON_PERCENT_RE.search(text) or _DEAL_PERCENT_RE.search(text)
    return float(match.group(1)) if match else None


def _coupon_absolute(text: str | None) -> Decimal | None:
    if not text:
        return None
    match = _COUPON_ABSOLUTE_RE.search(text)
    if match is None:
        return None
    return _decimal_or_none(match.group(1))


def _round_price(value: Decimal | float) -> float:
    decimal = value if isinstance(value, Decimal) else Decimal(str(value))
    return float(decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _build_field_status(
    *,
    title: _Merged,
    page_price: _Merged,
    list_price: _Merged,
    currency: _Merged,
    promo: _Promo,
) -> dict[str, FieldHealth]:
    promo_status: FieldHealth = "partial" if promo.promo_type == "unknown" else "ok"
    return {
        "title": title.status,
        "page_price": page_price.status,
        "list_price": list_price.status,
        "currency": currency.status,
        "promo_type": promo_status,
    }
