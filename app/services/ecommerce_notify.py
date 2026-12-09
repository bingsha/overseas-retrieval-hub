"""Feishu interactive card builders for e-commerce alerts.

纯函数：输入快照与变更，输出飞书卡片 JSON；不联网、不读配置。

卡片遵循飞书消息卡片 JSON 1.0（自定义机器人 webhook 兼容性最好）：
``header`` + ``markdown`` / ``column_set`` / ``hr`` / ``note`` 分块。
不把多列数据拼进单段 ``lark_md``——飞书按文本流渲染，长标题会把列挤乱。

参考：
- 自定义机器人：https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot
- 多列布局：https://open.feishu.cn/document/common-capabilities/message-card/message-cards-content/column-set
- Markdown 语法：https://open.feishu.cn/document/common-capabilities/message-card/message-cards-content/using-markdown-tags
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.models.ecommerce import EcommerceSnapshot
from app.services.ecommerce_changes import PriceChange

_CARD_HEADER_BLUE = "blue"
_CARD_HEADER_GREEN = "green"
_CARD_HEADER_RED = "red"
_CARD_HEADER_GREY = "grey"

_TITLE_MAX = 64
_PROMO_MAX = 32
_REASON_MAX = 40
_ERROR_MAX = 80

# 飞书 markdown 特殊字符需 HTML 转义，否则商品标题里的 * ~ [ ] 会破坏排版。
_MD_ESCAPES = {
    "&": "&amp;",
    "<": "&#60;",
    ">": "&#62;",
    "*": "&#42;",
    "~": "&#126;",
    "`": "&#96;",
    "[": "&#91;",
    "]": "&#93;",
    "_": "&#95;",
    "!": "&#33;",
    "-": "&#45;",
}


def build_change_card(snapshot: EcommerceSnapshot, change: PriceChange) -> dict:
    elements: list[dict] = [
        {"tag": "markdown", "content": f"**{_display_title(snapshot)}**"},
        {
            "tag": "markdown",
            "content": (
                f"<font color='grey'>ASIN {_escape_md(snapshot.asin)} · "
                f"{_escape_md(snapshot.marketplace)}</font>"
            ),
        },
        {"tag": "hr"},
    ]
    if "page_price" in change.fields:
        elements.append({"tag": "markdown", "content": _price_change_markdown(change)})
    if "promo_type" in change.fields or "promo_text" in change.fields:
        elements.append({"tag": "markdown", "content": _promo_change_markdown(change)})
    elements.append(_action_button(snapshot.source_url))
    elements.append(_note(f"采集于 {_timestamp(snapshot.fetched_at)} · 数据来源 Amazon US"))
    return _card(
        title=f"价格变更 · {snapshot.asin}",
        template=_change_template(change),
        elements=elements,
    )


def build_no_data_card(marketplace: str, asin: str, error: str) -> dict:
    reason = _escape_md(_truncate(error, _ERROR_MAX))
    elements = [
        {
            "tag": "markdown",
            "content": (
                "**无数据**\n<font color='grey'>本次未取到价格，将在下次运行自动重试。</font>"
            ),
        },
        {
            "tag": "markdown",
            "content": (
                f"<font color='grey'>站点 {_escape_md(marketplace)} · "
                f"ASIN {_escape_md(asin)}</font>\n"
                f"原因：<font color='red'>{reason}</font>"
            ),
        },
    ]
    return _card(title=f"采集失败 · {asin}", template=_CARD_HEADER_RED, elements=elements)


def build_daily_summary_card(
    snapshots: list[EcommerceSnapshot],
    *,
    day: date,
    failures: list[tuple[str, str]] | None = None,
) -> dict:
    failure_rows = failures or []
    title = f"每日价格汇总 · {day.isoformat()}"
    if not snapshots and not failure_rows:
        return _card(
            title=title,
            template=_CARD_HEADER_GREY,
            elements=[
                {
                    "tag": "markdown",
                    "content": (
                        "**今日无数据**\n<font color='grey'>watchlist 中没有可展示的商品</font>"
                    ),
                }
            ],
        )

    elements: list[dict] = [_summary_stats(captured=len(snapshots), failed=len(failure_rows))]
    for snapshot in snapshots:
        elements.append({"tag": "hr"})
        elements.append(_summary_item(snapshot))
    if failure_rows:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='red'>**采集异常（{len(failure_rows)}）**</font>",
            }
        )
        elements.extend(_failure_row(asin, reason) for asin, reason in failure_rows)
    elements.append(_note(_summary_footer(snapshots)))
    return _card(
        title=title,
        template=_CARD_HEADER_RED if failure_rows and not snapshots else _CARD_HEADER_BLUE,
        elements=elements,
    )


def _summary_stats(*, captured: int, failed: int) -> dict:
    status = (
        f"<font color='red'>**{failed}**</font> 件异常"
        if failed
        else "<font color='green'>全部采集成功</font>"
    )
    return {
        "tag": "markdown",
        "content": (
            f"**{captured}** 件商品 · {status}\n"
            "<font color='grey'>Amazon US · 价格以采集时为准</font>"
        ),
    }


def _summary_item(snapshot: EcommerceSnapshot) -> dict:
    left = "\n".join(
        [
            f"**{_display_title(snapshot)}**",
            f"<font color='grey'>{_escape_md(snapshot.asin)} · {_promo_label(snapshot)}</font>",
        ]
    )
    right = "\n".join(
        [
            _price_markdown(snapshot),
            f"[查看 →]({snapshot.source_url})",
        ]
    )
    return {
        "tag": "column_set",
        # 窄屏上下堆叠，避免 3:2 分栏把长标题压成多行。
        "flex_mode": "stretch",
        "background_style": "default",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 3,
                "vertical_align": "top",
                "elements": [{"tag": "markdown", "content": left}],
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 2,
                "vertical_align": "top",
                "elements": [{"tag": "markdown", "text_align": "right", "content": right}],
            },
        ],
    }


def _failure_row(asin: str, reason: str) -> dict:
    safe_asin = _escape_md(_truncate(asin.replace("`", ""), 20))
    safe_reason = _escape_md(_truncate(reason, _REASON_MAX))
    return {
        "tag": "markdown",
        "content": f"**{safe_asin}**  <font color='grey'>无数据：{safe_reason}</font>",
    }


def _price_markdown(snapshot: EcommerceSnapshot) -> str:
    final = _final_price(snapshot)
    if final is None:
        return "<font color='grey'>价格缺失</font>"
    lines = [f"**{_money(final, snapshot.currency)}**"]
    if snapshot.list_price is not None and snapshot.list_price > final:
        discount = round((snapshot.list_price - final) / snapshot.list_price * 100)
        lines.append(
            f"<font color='grey'>~~{_money(snapshot.list_price, snapshot.currency)}~~</font> "
            f"<font color='green'>{discount}% off</font>"
        )
    return "\n".join(lines)


def _price_change_markdown(change: PriceChange) -> str:
    previous = change.previous.page_price
    current = change.current.page_price
    currency = change.current.currency
    if current is None:
        return f"价格：{_money(previous, currency)} → <font color='red'>价格缺失</font>"
    if previous is None:
        return f"价格：<font color='grey'>无</font> → **{_money(current, currency)}**"
    delta = current - previous
    if abs(delta) < 0.005 or previous <= 0:
        return f"价格：{_money(previous, currency)} → **{_money(current, currency)}**"
    color = "green" if delta < 0 else "red"
    arrow = "↓" if delta < 0 else "↑"
    percent = delta / previous * 100
    return (
        f"当前价 **{_money(current, currency)}**  "
        f"<font color='{color}'>{arrow} {_money(abs(delta), currency)}"
        f"（{percent:+.1f}%）</font>\n"
        f"<font color='grey'>上次 {_money(previous, currency)}</font>"
    )


def _promo_change_markdown(change: PriceChange) -> str:
    before = _promo_label(change.previous)
    after = _promo_label(change.current)
    if before == after:
        # 文案未变但促销类型变了：只显示文案会变成「X → X」，改标类型。
        if change.previous.promo_type != change.current.promo_type:
            return (
                f"促销类型：<font color='grey'>{change.previous.promo_type}</font>"
                f" → **{change.current.promo_type}**\n"
                f"<font color='grey'>{after}</font>"
            )
        # 极窄边界：不同文案截断后碰撞成同一标签，避免输出「X → X」。
        return f"促销：<font color='grey'>{before}</font>（文案有更新）"
    return f"促销：<font color='grey'>{before}</font> → **{after}**"


def _change_template(change: PriceChange) -> str:
    previous = change.previous.page_price
    current = change.current.page_price
    if previous is None or current is None or abs(current - previous) < 0.005:
        return _CARD_HEADER_BLUE
    return _CARD_HEADER_GREEN if current < previous else _CARD_HEADER_RED


def _summary_footer(snapshots: list[EcommerceSnapshot]) -> str:
    if not snapshots:
        return "数据来源 Amazon US"
    latest = max(snapshot.fetched_at for snapshot in snapshots)
    return f"最近采集 {_timestamp(latest)} · 数据来源 Amazon US"


def _action_button(url: str) -> dict:
    return {
        "tag": "action",
        "actions": [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "查看商品"},
                "url": url,
                "type": "primary",
            }
        ],
    }


def _note(content: str) -> dict:
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": content}]}


def _card(*, title: str, template: str, elements: list[dict]) -> dict:
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "elements": elements,
    }


def _final_price(snapshot: EcommerceSnapshot) -> float | None:
    if snapshot.estimated_final_price is not None:
        return snapshot.estimated_final_price
    return snapshot.page_price


def _display_title(snapshot: EcommerceSnapshot) -> str:
    return _escape_md(_truncate(snapshot.title or snapshot.asin, _TITLE_MAX))


def _promo_label(snapshot: EcommerceSnapshot) -> str:
    if snapshot.promo_type == "none":
        return "无促销"
    text = snapshot.promo_text or snapshot.promo_type
    return _escape_md(_truncate(text, _PROMO_MAX))


def _money(value: float | None, currency: str | None) -> str:
    if value is None:
        return "-"
    symbol = {"USD": "$", "GBP": "£", "EUR": "€"}.get(currency or "", "")
    return f"{symbol}{value:.2f}"


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _escape_md(text: str) -> str:
    return "".join(_MD_ESCAPES.get(char, char) for char in text)
