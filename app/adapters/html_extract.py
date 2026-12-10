"""HTML 正文提取：BeautifulSoup + JSON-LD / OpenGraph（纯函数，便于单测）。

``docs/architecture.md`` 规划使用 Trafilatura；当前 1C1G 镜像未安装该依赖，
阶段 2 先用标准库解析器 + BS4 实现同等职责的正文清洗，后续可无痛替换。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

BOILERPLATE_TAGS = (
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "iframe",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "button",
)
CONTENT_SELECTORS = ("article", "main", "[role='main']", "body")
BLOCK_PAGE_STRONG_MARKERS = (
    "enable javascript and cookies to continue",
    "verify you are human",
    "are you a robot",
    "cf-chl",
    "just a moment...",
)
BLOCK_PAGE_WEAK_MARKERS = (
    "unusual traffic",
    "access denied",
    "captcha",
)


@dataclass(frozen=True)
class ExtractedPage:
    title: str | None
    text: str
    text_truncated: bool
    canonical_url: str | None
    description: str | None
    published_at: datetime | None


def extract_html_page(
    html: str,
    *,
    base_url: str,
    max_text_chars: int,
) -> ExtractedPage:
    """Extract readable text plus traceable metadata from an HTML document."""
    soup = BeautifulSoup(html, "html.parser")
    structured = _structured_data(soup)

    title = (
        _first_text(soup, "meta[property='og:title']", attribute="content")
        or _optional_str(structured.get("headline"))
        or _first_text(soup, "meta[name='twitter:title']", attribute="content")
        or _normalise_text(soup.title.get_text() if soup.title is not None else None)
    )
    description = (
        _first_text(soup, "meta[name='description']", attribute="content")
        or _first_text(soup, "meta[property='og:description']", attribute="content")
        or _optional_str(structured.get("description"))
    )
    canonical_url = _absolute_http_url(
        _first_text(soup, "link[rel='canonical']", attribute="href"),
        base_url,
    )
    published_at = _parse_datetime(
        _first_text(soup, "meta[property='article:published_time']", attribute="content")
        or _first_text(soup, "meta[name='pubdate']", attribute="content")
        or _optional_str(structured.get("datePublished"))
        or _first_text(soup, "time", attribute="datetime")
    )

    for tag in soup(list(BOILERPLATE_TAGS)):
        tag.decompose()

    container = _content_container(soup)
    text = _normalise_text(container.get_text("\n") if container is not None else "") or ""
    text_truncated = len(text) > max_text_chars
    if text_truncated:
        text = text[:max_text_chars].rstrip()

    return ExtractedPage(
        title=title,
        text=text,
        text_truncated=text_truncated,
        canonical_url=canonical_url,
        description=description,
        published_at=published_at,
    )


def looks_like_block_page(html: str, text: str) -> bool:
    """Detect anti-bot/interstitial pages that still answer HTTP 200.

    Run B 的证据显示 Amazon 等站点会用 200 返回 JS 校验页或导航壳；这类
    响应必须显式失败，不能当作正文交给调用方。弱标记只在正文极短时生效，
    避免把讨论验证码的正常长文误判成拦截页。
    """
    haystack = f"{html[:30000]}\n{text[:2000]}".lower()
    if any(marker in haystack for marker in BLOCK_PAGE_STRONG_MARKERS):
        return True
    return len(text) < 600 and any(marker in haystack for marker in BLOCK_PAGE_WEAK_MARKERS)


def _content_container(soup: BeautifulSoup) -> Any:
    for selector in CONTENT_SELECTORS:
        node = soup.select_one(selector)
        if node is not None and node.get_text(strip=True):
            return node
    return soup.body if soup.body is not None else soup


def _structured_data(soup: BeautifulSoup) -> dict[str, Any]:
    for script in soup.select("script[type='application/ld+json']"):
        raw = script.get_text(strip=True)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        for entry in _flatten_json_ld(payload):
            if isinstance(entry, dict) and any(
                key in entry for key in ("headline", "datePublished", "description")
            ):
                return entry
    return {}


def _flatten_json_ld(payload: object) -> list[object]:
    if isinstance(payload, list):
        return list(payload)
    if isinstance(payload, dict):
        graph = payload.get("@graph")
        if isinstance(graph, list):
            return [payload, *graph]
        return [payload]
    return []


def _first_text(soup: BeautifulSoup, selector: str, *, attribute: str) -> str | None:
    node = soup.select_one(selector)
    if node is None:
        return None
    return _normalise_text(node.get(attribute))


def _normalise_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lines = [" ".join(line.split()) for line in value.splitlines()]
    compact = "\n".join(line for line in lines if line)
    return compact or None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _absolute_http_url(value: str | None, base_url: str) -> str | None:
    if value is None:
        return None
    absolute = urljoin(base_url, value)
    return absolute if urlsplit(absolute).scheme in {"http", "https"} else None


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    normalised = candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
    try:
        parsed = datetime.fromisoformat(normalised)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
