from __future__ import annotations

import pytest

from app.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Testing settings: deterministic token, quiet logs, no .env leakage."""
    return Settings(_env_file=None, api_token="test-token", log_level="ERROR")
