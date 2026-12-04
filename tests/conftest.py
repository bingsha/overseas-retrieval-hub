from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.config import Settings

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Testing settings: deterministic token, quiet logs, isolated SQLite file."""
    return Settings(
        _env_file=None,
        api_token="test-token",
        log_level="ERROR",
        sqlite_path=tmp_path / "retrieval.db",
    )
