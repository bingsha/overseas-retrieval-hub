"""Runtime configuration loaded from environment variables and .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class Settings(BaseSettings):
    """Single source of truth for runtime settings.

    Values come from environment variables first, then ``.env``. The API token
    lives in ``RETRIEVAL_API_TOKEN`` so that the public gateway credential is
    never confused with upstream provider keys.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    api_token: SecretStr = Field(default=SecretStr(""), alias="RETRIEVAL_API_TOKEN")
    github_token: SecretStr = Field(default=SecretStr(""), alias="GITHUB_TOKEN")
    github_base_url: str = "https://api.github.com"
    osv_base_url: str = "https://api.osv.dev"
    deps_dev_base_url: str = "https://api.deps.dev"
    openalex_base_url: str = "https://api.openalex.org"
    openalex_mailto: str = ""
    amazon_base_url: str = "https://www.amazon.com"
    egress_url: str = "https://ipinfo.io/json"
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_api_key: SecretStr = Field(default=SecretStr(""), alias="DEEPSEEK_API_KEY")
    watchlist_path: Path = Path("./config/watchlists.yaml")
    lark_webhook_url: SecretStr = Field(default=SecretStr(""), alias="LARK_WEBHOOK_URL")
    sqlite_path: Path = Path("./data/retrieval.db")
    cache_enabled: bool = True
    rate_limit_per_minute: int = Field(default=60, ge=0)
    upstream_rate_limit_per_minute: int = Field(default=60, ge=0)
    searxng_base_url: str | None = None
    http_timeout_seconds: float = Field(default=20.0, gt=0)
    fetch_concurrency: int = Field(default=2, ge=1, le=8)
    fetch_max_bytes: int = Field(default=2_000_000, ge=1024)
    fetch_max_text_chars: int = Field(default=20_000, ge=200)
    fetch_min_text_chars: int = Field(default=200, ge=0)
    log_level: str = "INFO"

    @field_validator("log_level")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        normalised = value.strip().upper()
        if normalised not in LOG_LEVELS:
            allowed = ", ".join(sorted(LOG_LEVELS))
            raise ValueError(f"log_level must be one of: {allowed}")
        return normalised


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings for the ASGI entry point."""
    return Settings()
