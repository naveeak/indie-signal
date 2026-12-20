"""Typed, validated application configuration.

All secrets come from the environment (or a local ``.env``). Nothing in this
module is ever logged verbatim; see :mod:`project_signal.logging`.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _project_root() -> Path:
    override = os.environ.get("PROJECT_SIGNAL_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "prompts").is_dir() or (cwd / "pyproject.toml").is_file():
        return cwd
    source_tree = Path(__file__).resolve().parents[2]
    if (source_tree / "prompts").is_dir():
        return source_tree
    return cwd


PROJECT_ROOT = _project_root()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Storage ---------------------------------------------------------
    database_url: str = "sqlite:///./data/project_signal.db"

    # --- AI --------------------------------------------------------------
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model_discovery: str = ""
    openrouter_model_reasoning: str = ""

    ai_monthly_limit_usd: float = Field(default=5.00, gt=0)
    ai_stop_threshold_usd: float = Field(default=4.50, gt=0)
    ai_paid_calls_enabled: bool = False
    ai_dry_run: bool = False
    ai_unknown_cost_reserve_usd: float = Field(default=0.02, ge=0)
    ai_input_price_per_mtok: float | None = None
    ai_output_price_per_mtok: float | None = None
    ai_max_json_retries: int = Field(default=2, ge=0, le=5)
    ai_max_requests_per_run: int = Field(default=20, ge=0, le=200)
    ai_timeout_seconds: float = Field(default=90.0, gt=0)
    ai_reasoning_enabled: bool = True

    # --- Telegram --------------------------------------------------------
    telegram_bot_token: str = ""
    telegram_allowed_user_ids: str = ""

    # --- Runtime ---------------------------------------------------------
    tz: str = "Asia/Kolkata"
    log_level: str = "INFO"
    gdelt_enabled: bool = True
    rss_enabled: bool = True
    source_registry_path: str = "config/sources.json"

    # --- HTTP / SSRF safety ---------------------------------------------
    max_article_bytes: int = Field(default=2_000_000, ge=1024)
    http_timeout_seconds: float = Field(default=20.0, gt=0)
    max_redirects: int = Field(default=3, ge=0, le=10)
    http_global_requests_per_minute: int = Field(default=60, ge=1)
    http_domain_requests_per_minute: int = Field(default=10, ge=1)

    # --- Collection ------------------------------------------------------
    rss_max_items_per_feed: int = Field(default=40, ge=1, le=500)
    gdelt_max_records: int = Field(default=50, ge=1, le=250)
    gdelt_timespan: str = "1d"
    fetch_full_text: bool = True
    max_fetches_per_run: int = Field(default=80, ge=0, le=1000)

    # --- Retention -------------------------------------------------------
    extracted_text_max_chars: int = Field(default=200_000, ge=1000)
    extracted_text_retention_days: int = Field(default=90, ge=1)
    log_retention_days: int = Field(default=30, ge=1)

    # --- Scheduling (HH:MM in ``tz``; weekly uses "Day HH:MM") -----------
    schedule_collection_overnight: str = "06:30"
    schedule_ranking: str = "07:30"
    schedule_collection_incremental: str = "12:30"
    schedule_connections: str = "13:00"
    schedule_deep_research: str = "18:00"
    schedule_editorial: str = "19:00"
    schedule_briefing: str = "20:00"
    schedule_weekly: str = "Sun 10:00"

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: object) -> object:
        """Accept the URL forms cloud providers commonly hand out.

        SQLAlchemy no longer ships a ``postgres`` dialect. PostgreSQL URLs
        without an explicit driver must use the installed Psycopg 3 driver.
        """
        if not isinstance(value, str):
            return value
        url = value.strip()
        scheme, separator, rest = url.partition("://")
        if not separator:
            return url
        normalized = scheme.lower()
        if normalized in {
            "postgres",
            "postgresql",
            "postgres+psycopg",
            "postgres+psycopg2",
            "postgresql+psycopg2",
        }:
            normalized = "postgresql+psycopg"
        return f"{normalized}://{rest}"

    @field_validator("ai_input_price_per_mtok", "ai_output_price_per_mtok", mode="before")
    @classmethod
    def _empty_price_is_unknown(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_log_level(cls, value: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = value.upper()
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return upper

    @model_validator(mode="after")
    def _validate_budget(self) -> Settings:
        if self.ai_stop_threshold_usd > self.ai_monthly_limit_usd:
            raise ValueError("AI_STOP_THRESHOLD_USD must not exceed AI_MONTHLY_LIMIT_USD")
        return self

    @property
    def allowed_telegram_user_ids(self) -> frozenset[int]:
        """Parse comma/space separated numeric Telegram user IDs."""
        raw = self.telegram_allowed_user_ids.strip()
        if not raw:
            return frozenset()
        ids: set[int] = set()
        for chunk in raw.replace(" ", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                ids.add(int(chunk))
            except ValueError as exc:  # pragma: no cover - defensive
                raise ValueError("TELEGRAM_ALLOWED_USER_IDS must contain numeric IDs") from exc
        return frozenset(ids)

    @property
    def prompts_dir(self) -> Path:
        return PROJECT_ROOT / "prompts"

    @property
    def source_registry_file(self) -> Path:
        path = Path(self.source_registry_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def ai_configured(self) -> bool:
        return bool(
            self.openrouter_api_key
            and self.openrouter_model_discovery
            and self.openrouter_model_reasoning
        )

    def redacted_dict(self) -> dict[str, object]:
        """Return a log-safe configuration summary (no secrets)."""
        return {
            "database_url": _redact_database_url(self.database_url),
            "ai_configured": self.ai_configured,
            "ai_paid_calls_enabled": self.ai_paid_calls_enabled,
            "ai_dry_run": self.ai_dry_run,
            "ai_monthly_limit_usd": self.ai_monthly_limit_usd,
            "ai_stop_threshold_usd": self.ai_stop_threshold_usd,
            "telegram_allowlist_size": len(self.allowed_telegram_user_ids),
            "tz": self.tz,
            "gdelt_enabled": self.gdelt_enabled,
            "rss_enabled": self.rss_enabled,
        }


def _redact_database_url(url: str) -> str:
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" in rest:
        _, host_part = rest.rsplit("@", 1)
        return f"{scheme}://***@{host_part}"
    return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
