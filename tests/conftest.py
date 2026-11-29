from __future__ import annotations

import pytest

from project_signal.config import Settings
from project_signal.db import Database


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        ai_paid_calls_enabled=False,
        ai_dry_run=True,
        http_global_requests_per_minute=1000,
        http_domain_requests_per_minute=1000,
        http_timeout_seconds=2,
        max_redirects=3,
        max_article_bytes=200_000,
    )


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database.from_settings(settings)
    database.create_all()
    yield database
    database.dispose()


@pytest.fixture
def ai_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "ai_paid_calls_enabled": True,
            "ai_dry_run": False,
            "openrouter_api_key": "test-key",
            "openrouter_model_discovery": "test/discovery",
            "openrouter_model_reasoning": "test/reasoning",
            "ai_monthly_limit_usd": 5.0,
            "ai_stop_threshold_usd": 4.5,
            "ai_unknown_cost_reserve_usd": 0.02,
        }
    )
