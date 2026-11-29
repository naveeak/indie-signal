from __future__ import annotations

import pytest
from pydantic import ValidationError

from project_signal.config import Settings


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "postgres://user:pass@db.example.com:5432/project_signal",
            "postgresql+psycopg://user:pass@db.example.com:5432/project_signal",
        ),
        (
            "postgresql://user:pass@db.example.com:5432/project_signal",
            "postgresql+psycopg://user:pass@db.example.com:5432/project_signal",
        ),
        (
            "postgresql+psycopg2://user:pass@db.example.com/project_signal",
            "postgresql+psycopg://user:pass@db.example.com/project_signal",
        ),
        (
            "postgres+psycopg://user:pass@db.example.com/project_signal",
            "postgresql+psycopg://user:pass@db.example.com/project_signal",
        ),
        (
            "postgres+psycopg2://user:pass@db.example.com/project_signal",
            "postgresql+psycopg://user:pass@db.example.com/project_signal",
        ),
        (
            "postgresql+psycopg://user:pass@db.example.com/project_signal",
            "postgresql+psycopg://user:pass@db.example.com/project_signal",
        ),
        (
            "  postgresql://user:pass@db.example.com/project_signal?sslmode=require  ",
            "postgresql+psycopg://user:pass@db.example.com/project_signal?sslmode=require",
        ),
        (
            "sqlite:///./data/project_signal.db",
            "sqlite:///./data/project_signal.db",
        ),
    ],
)
def test_database_url_is_normalized(given: str, expected: str) -> None:
    assert Settings(_env_file=None, database_url=given).database_url == expected


def test_redacted_database_url_hides_credentials() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://signal:secret@db.example.com/project_signal",
    )
    redacted = settings.redacted_dict()
    assert redacted["database_url"] == "postgresql+psycopg://***@db.example.com/project_signal"
    assert "secret" not in str(redacted)


def test_empty_ai_prices_become_unknown() -> None:
    settings = Settings(
        _env_file=None,
        ai_input_price_per_mtok="",
        ai_output_price_per_mtok=" ",
    )
    assert settings.ai_input_price_per_mtok is None
    assert settings.ai_output_price_per_mtok is None


def test_telegram_allowlist_parses_numeric_ids() -> None:
    settings = Settings(
        _env_file=None,
        telegram_allowed_user_ids="123, 456 789",
    )
    assert settings.allowed_telegram_user_ids == frozenset({123, 456, 789})


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="verbose")
