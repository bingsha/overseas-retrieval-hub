"""Feishu interactive card builders for e-commerce alerts.

纯函数：输入快照与变更，输出飞书卡片 JSON；不联网、不读配置。
"""

from __future__ import annotations

from datetime import date

from app.models.ecommerce import EcommerceSnapshot
from app.services.ecommerce_changes import PriceChange

_CARD_HEADER_BLUE = "blue"
_CARD_HEADER_RED = "red"
_CARD_HEADER_GREY = "grey"


def build_change_card(snapshot: EcommerceSnapshot, change: PriceChange) -> dict:
    lines = [f"**{snapshot.title or snapshot.asin}**", f"ASIN: `{snapshot.asin}`"]
    if "page_price" in change.fields:
        lines.append(
            f"价格: {_money(change.previous.page_price, snapshot.currency)}"
            f" → {_money(change.current.page_price, snapshot.currency)}"
        )
    if "promo_type" in change.fields or "promo_text" in change.fields:
        before = _promo(change.previous)
        after = _promo(change.current)
        lines.append(f"促销: {before} → {after}")
    lines.append(f"[商品页]({snapshot.source_url})")
    return _card(
        title=f"价格变更 · {snapshot.asin}",
        template=_CARD_HEADER_BLUE,
        content="\n".join(lines),
    )


def build_no_data_card(marketplace: str, asin: str, error: str) -> dict:
    content = "\n".join(
        [
            "**无数据**",
            f"站点: `{marketplace}`",
            f"ASIN: `{asin}`",
            f"原因: {error}",
        ]
    )
    return _card(title=f"采集失败 · {asin}", template=_CARD_HEADER_RED, content=content)


def build_daily_summary_card(
    snapshots: list[EcommerceSnapshot],
    *,
    day: date,
    failures: list[tuple[str, str]] | None = None,
) -> dict:
    failure_rows = failures or []
    if not snapshots and not failure_rows:
        return _card(
            title=f"每日价格汇总 · {day.isoformat()}",
            template=_CARD_HEADER_GREY,
            content="**今日无数据**",
        )
    lines = ["**商品 | 原价 | 促销 | 折后价 | 链接**"]
    for snapshot in snapshots:
        promo = snapshot.promo_text or "-"
        if len(promo) > 40:
            promo = promo[:37] + "..."
        lines.append(
            f"{snapshot.title or snapshot.asin} | "
            f"{_money(snapshot.list_price, snapshot.currency)} | "
            f"{promo} | "
            f"{_money(snapshot.estimated_final_price or snapshot.page_price, snapshot.currency)} | "
            f"[链接]({snapshot.source_url})"
        )
    for asin, reason in failure_rows:
        if len(reason) > 30:
            reason = reason[:27] + "..."
        lines.append(f"{asin} | - | 无数据（{reason}） | - | -")
    return _card(
        title=f"每日价格汇总 · {day.isoformat()}",
        template=_CARD_HEADER_BLUE,
        content="\n".join(lines),
    )


def _card(*, title: str, template: str, content: str) -> dict:
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": content}},
        ],
    }


def _money(value: float | None, currency: str | None) -> str:
    if value is None:
        return "-"
    symbol = {"USD": "$", "GBP": "£", "EUR": "€"}.get(currency or "", "")
    return f"{symbol}{value:.2f}"


def _promo(snapshot: EcommerceSnapshot) -> str:
    if snapshot.promo_type == "none":
        return "无"
    text = snapshot.promo_text or snapshot.promo_type
    return f"{snapshot.promo_type}（{text}）"
