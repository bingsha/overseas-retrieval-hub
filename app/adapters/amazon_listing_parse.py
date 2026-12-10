"""Pure parser for Amazon listing variant matrices (M4-a contract).

只读取页面内嵌的 ``dimensions`` 与 ``dimensionValuesDisplayData``：
- ``dimensions`` 顺序即页面维度顺序；
- ``dimensionValuesDisplayData`` 是 ASIN → 维度取值的实际组合，禁止笛卡尔积。

真实页面契约仍待 M4-b 样本确认；本模块只保证「无数据 / 结构不符即
``parse_failed``」，绝不返回「1 个无颜色无尺码变体」的假矩阵。
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from app.errors import ApiError, ErrorCode
from app.models.ecommerce import VariantMatrix, VariantOption

_ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")
_JSON_DECODER = json.JSONDecoder()
_SCRIPT_RE = re.compile(r"<script[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)


def parse_listing_page(
    html: str,
    *,
    source_url: str,
    fetched_at: datetime,
) -> VariantMatrix:
    dimensions_raw, values_raw = _matrix_values(html)
    dimensions = _normalise_dimensions(dimensions_raw)
    variants = _build_variants(values_raw, dimensions)
    return VariantMatrix(
        dimensions=dimensions,
        variants=variants,
        variant_count=len(variants),
        source_url=source_url,
        fetched_at=fetched_at,
    )


def _matrix_values(html: str) -> tuple[object | None, object | None]:
    """Extract dimensions and mapping from the same script block.

    两者分处不同 script 时无法证明标签与取值来自同一矩阵，
    宁可 ``parse_failed`` 也不产出错误维度名。
    """
    for script in _SCRIPT_RE.findall(html):
        dimensions = _embedded_value(script, "dimensions", expected_type=list)
        values = _embedded_value(script, "dimensionValuesDisplayData", expected_type=dict)
        if dimensions is not None and values is not None:
            return dimensions, values
    return None, None


def _embedded_value(html: str, key: str, *, expected_type: type) -> object | None:
    """Find ``"key": <json>`` anywhere in the page and decode the first matching type.

    页面其它位置也可能出现同名字段（例如商品尺寸的 ``dimensions``），
    因此只接受期望类型，避免把无关字段当成矩阵数据。
    """
    pattern = re.compile(r'"' + re.escape(key) + r'"\s*:')
    for match in pattern.finditer(html):
        start = match.end()
        while start < len(html) and html[start].isspace():
            start += 1
        try:
            value, _ = _JSON_DECODER.raw_decode(html, start)
        except ValueError:
            continue
        if isinstance(value, expected_type):
            return value
    return None


def _normalise_dimensions(value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "listing page has no dimension data",
        )
    dimensions: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "listing page has an invalid dimension name",
            )
        dimensions.append(item.strip())
    if len(set(dimensions)) != len(dimensions):
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "listing page has duplicate dimension names",
        )
    return dimensions


def _build_variants(value: object, dimensions: list[str]) -> list[VariantOption]:
    if not isinstance(value, dict) or not value:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "listing page has no variant matrix data",
        )

    variants: list[VariantOption] = []
    for raw_asin, raw_values in value.items():
        if not isinstance(raw_asin, str):
            raise ApiError(502, ErrorCode.PARSE_FAILED, "listing page has an invalid variant ASIN")
        asin = raw_asin.strip().upper()
        if _ASIN_PATTERN.fullmatch(asin) is None:
            raise ApiError(502, ErrorCode.PARSE_FAILED, "listing page has an invalid variant ASIN")
        if not isinstance(raw_values, list) or len(raw_values) != len(dimensions):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "listing page has an invalid dimension mapping",
            )
        values: dict[str, str] = {}
        for dimension, raw_value in zip(dimensions, raw_values, strict=True):
            if not isinstance(raw_value, str) or not raw_value.strip():
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "listing page has an invalid dimension value",
                )
            values[dimension] = raw_value.strip()
        variants.append(VariantOption(asin=asin, values=values))

    if not variants:
        raise ApiError(502, ErrorCode.PARSE_FAILED, "listing page has no variants")
    return variants
