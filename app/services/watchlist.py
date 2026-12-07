"""Watchlist configuration loaded from YAML.

格式沿用 ``config/watchlists.example.yaml`` 的 ``ecommerce.items``；ASIN 不在
加载期做正则校验（样例文件含占位符），由任务在运行时跳过并告警。
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.models.ecommerce import Marketplace


class WatchlistItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketplace: Marketplace = "amazon_us"
    asin: str
    priority: str = "normal"


class EcommerceWatchlist(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    update_interval_seconds: int = Field(default=86400, ge=60)
    items: list[WatchlistItem] = Field(default_factory=list)


class Watchlists(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    ecommerce: EcommerceWatchlist


def load_watchlists(path: str | Path) -> Watchlists:
    """Parse the watchlist file; raises FileNotFoundError or ValueError."""
    resolved = Path(path)
    if not resolved.is_file():
        raise FileNotFoundError(f"watchlist file not found: {resolved}")

    try:
        raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"watchlist file is not valid YAML: {exc}") from exc

    if not isinstance(raw, dict) or "ecommerce" not in raw:
        raise ValueError("watchlist file missing required section: ecommerce")

    try:
        return Watchlists.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"invalid watchlist configuration: {exc}") from exc
