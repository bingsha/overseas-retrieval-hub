from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "RETRIEVAL_API_TOKEN",
        "API_TOKEN",
        "LOG_LEVEL",
        "SQLITE_PATH",
        "CACHE_ENABLED",
        "RATE_LIMIT_PER_MINUTE",
        "UPSTREAM_RATE_LIMIT_PER_MINUTE",
        "GITHUB_TOKEN",
        "OPENALEX_MAILTO",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.api_token.get_secret_value() == ""
    assert settings.http_timeout_seconds == 20.0
    assert settings.fetch_concurrency == 2
    assert settings.cache_enabled is True
    assert settings.rate_limit_per_minute == 60
    assert settings.upstream_rate_limit_per_minute == 60
    assert settings.log_level == "INFO"


def test_api_token_reads_canonical_env_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIEVAL_API_TOKEN", "from-env")

    settings = Settings(_env_file=None)

    assert settings.api_token.get_secret_value() == "from-env"


def test_token_is_masked_in_repr(settings: Settings) -> None:
    assert "test-token" not in repr(settings)


def test_log_level_is_normalised() -> None:
    settings = Settings(_env_file=None, log_level="debug")

    assert settings.log_level == "DEBUG"


def test_log_level_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="verbose")


@pytest.mark.parametrize("concurrency", [0, 9])
def test_fetch_concurrency_is_bounded(concurrency: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, fetch_concurrency=concurrency)


@pytest.mark.parametrize(
    ("field", "value"),
    [("http_timeout_seconds", 0), ("fetch_concurrency", 0)],
)
def test_positive_limits(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def test_rate_limits_allow_zero_to_disable() -> None:
    settings = Settings(
        _env_file=None,
        rate_limit_per_minute=0,
        upstream_rate_limit_per_minute=0,
    )

    assert settings.rate_limit_per_minute == 0
    assert settings.upstream_rate_limit_per_minute == 0


@pytest.mark.parametrize("field", ["rate_limit_per_minute", "upstream_rate_limit_per_minute"])
def test_rate_limits_reject_negative(field: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: -1})


def test_web_fetch_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("SEARXNG_BASE_URL", raising=False)

    settings = Settings(_env_file=None)

    assert settings.fetch_max_bytes == 2_000_000
    assert settings.fetch_max_text_chars == 20_000
    assert settings.fetch_min_text_chars == 200
    assert settings.deepseek_api_key.get_secret_value() == ""
    assert settings.searxng_base_url is None


def test_deepseek_key_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")

    settings = Settings(_env_file=None)

    assert settings.deepseek_api_key.get_secret_value() == "ds-test"
    assert "ds-test" not in repr(settings)
