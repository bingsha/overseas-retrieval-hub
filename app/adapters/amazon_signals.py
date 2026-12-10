"""Shared text-level signals for Amazon pages: money, currency and page ASIN.

本模块保持纯函数：不联网、不依赖请求上下文。``amazon_parse`` 与适配器共用
同一套金额/币种识别，避免两处规则漂移。
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from bs4 import BeautifulSoup

_MONEY_RE = re.compile(
    r"^(?:(?P<code>CNY|RMB|USD|GBP|EUR|人民币)\s*)?"
    r"(?P<symbol>[$£€¥￥])?\s*"
    r"(?P<amount>[\d,]+(?:\.\d+)?)"
    r"(?:\s*(?P<suffix>CNY|RMB|USD|GBP|EUR|人民币))?$",
    re.IGNORECASE,
)
_ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")
_DP_PATH_RE = re.compile(r"/(?:dp|gp/product)/([A-Za-z0-9]{10})(?:[/?#]|$)")


def decimal_or_none(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None


def money_to_float(value: Any) -> float | None:
    """Normalise a price candidate; returns None for absent/unparsable input."""
    decimal = decimal_or_none(value)
    if decimal is None or not decimal.is_finite() or decimal <= 0:
        return None
    return float(decimal)


def parse_money_text(text: str) -> float | None:
    match = _MONEY_RE.match(text.strip())
    if match is None:
        return None
    return money_to_float(match.group("amount"))


def currency_from_text(text: str) -> str | None:
    """显式货币代码优先，其次符号；都缺失返回 None。"""
    match = _MONEY_RE.match(text.strip())
    if match is None:
        return None
    code = (match.group("code") or match.group("suffix") or "").upper()
    if code in {"CNY", "RMB", "人民币"}:
        return "CNY"
    if code:
        return code
    symbol = match.group("symbol")
    if symbol == "$":
        return "USD"
    if symbol == "£":
        return "GBP"
    if symbol == "€":
        return "EUR"
    if symbol in {"¥", "￥"}:
        return "CNY"
    return None


def page_asin_signals(html: str) -> list[str]:
    """Return every ASIN the page claims to describe, normalised to uppercase.

    信号源：隐藏 input ``#ASIN`` 与 canonical 链接中的 ``/dp/<ASIN>``。
    无信号返回空列表；调用方必须把空列表视为不可信页面。
    """
    soup = BeautifulSoup(html, "html.parser")
    signals: list[str] = []

    for tag in soup.find_all("input"):
        if tag.get("id") != "ASIN" and tag.get("name") != "ASIN":
            continue
        value = tag.get("value")
        text = value.strip() if isinstance(value, str) and value.strip() else None
        if text is None:
            continue
        normalised = text.upper()
        if _ASIN_PATTERN.fullmatch(normalised) and normalised not in signals:
            signals.append(normalised)

    canonical = soup.find("link", rel="canonical")
    href = canonical.get("href") if canonical else None
    text = href.strip() if isinstance(href, str) and href.strip() else None
    if text:
        match = _DP_PATH_RE.search(text)
        if match:
            normalised = match.group(1).upper()
            if normalised not in signals:
                signals.append(normalised)
    return signals
