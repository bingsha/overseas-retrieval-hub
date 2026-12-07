"""watchlist 配置加载测试：样例可读、结构错误可定位、enabled 可关闭。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.services.watchlist import load_watchlists

if TYPE_CHECKING:
    from pathlib import Path


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_loads_example_watchlist() -> None:
    watchlists = load_watchlists("config/watchlists.example.yaml")

    assert watchlists.ecommerce.enabled is False
    assert watchlists.ecommerce.update_interval_seconds == 86400
    assert watchlists.ecommerce.items[0].marketplace == "amazon_us"
    assert watchlists.ecommerce.items[0].asin == "REPLACE_WITH_ASIN"


def test_loads_enabled_items(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "watchlists.yaml",
        """
version: 1
ecommerce:
  enabled: true
  update_interval_seconds: 86400
  items:
    - marketplace: amazon_us
      asin: B0EXAMPLE1
      priority: high
    - marketplace: amazon_us
      asin: B0EXAMPLE2
""",
    )

    watchlists = load_watchlists(path)

    assert watchlists.ecommerce.enabled is True
    assert [item.asin for item in watchlists.ecommerce.items] == ["B0EXAMPLE1", "B0EXAMPLE2"]
    assert watchlists.ecommerce.items[1].priority == "normal"


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_watchlists(tmp_path / "absent.yaml")


def test_missing_ecommerce_section_raises(tmp_path: Path) -> None:
    path = _write(tmp_path / "watchlists.yaml", "version: 1\n")

    with pytest.raises(ValueError, match="ecommerce"):
        load_watchlists(path)


def test_invalid_structure_reports_path(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "watchlists.yaml",
        "ecommerce:\n  enabled: true\n  items: B0EXAMPLE1\n",
    )

    with pytest.raises(ValueError, match="ecommerce"):
        load_watchlists(path)


def test_unsupported_marketplace_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "watchlists.yaml",
        """
ecommerce:
  enabled: true
  items:
    - marketplace: amazon_uk
      asin: B0EXAMPLE1
""",
    )

    with pytest.raises(ValueError, match="amazon_uk"):
        load_watchlists(path)
