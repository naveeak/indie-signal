from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from project_signal.ai.budget import (
    AIBudgetError,
    AIConfigurationError,
    BudgetExceeded,
    BudgetManager,
)
from project_signal.config import Settings
from project_signal.db import Database
from project_signal.enums import CostConfidence
from project_signal.models import ModelUsage


def test_paid_calls_disabled_blocks_spend(settings: Settings, db: Database) -> None:
    with db.session() as session:
        with pytest.raises(AIBudgetError):
            BudgetManager(session, settings).assert_can_spend()


def test_dry_run_blocks_spend(ai_settings: Settings, db: Database) -> None:
    dry = ai_settings.model_copy(update={"ai_dry_run": True})
    with db.session() as session:
        with pytest.raises(AIBudgetError):
            BudgetManager(session, dry).assert_can_spend()


def test_missing_configuration_is_reported(ai_settings: Settings, db: Database) -> None:
    unconfigured = ai_settings.model_copy(update={"openrouter_api_key": ""})
    with db.session() as session:
        with pytest.raises(AIConfigurationError):
            BudgetManager(session, unconfigured).assert_can_spend()


def test_reported_cost_counts_toward_threshold(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        budget = BudgetManager(session, ai_settings)
        budget.record_usage(
            model="test/model",
            purpose="unit",
            input_tokens=10,
            output_tokens=10,
            reported_cost_usd=4.5,
        )
        status = budget.status()
        assert status.spent_usd == pytest.approx(4.5)
        assert status.remaining_usd == pytest.approx(0.5)
        assert status.can_spend is False
        with pytest.raises(BudgetExceeded):
            budget.assert_can_spend()


def test_estimated_call_near_threshold_is_blocked(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        budget = BudgetManager(session, ai_settings)
        budget.record_usage(
            model="test/model",
            purpose="unit",
            input_tokens=0,
            output_tokens=0,
            reported_cost_usd=4.49,
        )
        with pytest.raises(BudgetExceeded):
            budget.assert_can_spend(estimated_cost_usd=0.02)


def test_unknown_cost_is_never_free(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        budget = BudgetManager(session, ai_settings)
        usage = budget.record_usage(
            model="test/model",
            purpose="unit",
            input_tokens=1000,
            output_tokens=1000,
            reported_cost_usd=None,
        )
        spent, unknown = budget.spent_usd()
        assert usage.cost_confidence == CostConfidence.UNKNOWN.value
        assert usage.estimated_cost_usd == pytest.approx(ai_settings.ai_unknown_cost_reserve_usd)
        assert spent == pytest.approx(ai_settings.ai_unknown_cost_reserve_usd)
        assert unknown == 1
        status = budget.status()
        assert "unknown" in str(status.as_dict()["warning"]).lower()


def test_estimated_cost_uses_configured_prices(ai_settings: Settings) -> None:
    priced = ai_settings.model_copy(
        update={"ai_input_price_per_mtok": 1.0, "ai_output_price_per_mtok": 2.0}
    )
    budget = BudgetManager.__new__(BudgetManager)
    budget._settings = priced  # type: ignore[attr-defined]
    assert budget.estimate_cost(1_000_000, 1_000_000) == pytest.approx(3.0)
    assert budget.estimate_cost(500_000, 0) == pytest.approx(0.5)


def test_estimated_cost_uses_prices_when_provider_omits_cost(
    ai_settings: Settings, db: Database
) -> None:
    priced = ai_settings.model_copy(
        update={"ai_input_price_per_mtok": 1.0, "ai_output_price_per_mtok": 2.0}
    )
    with db.session() as session:
        budget = BudgetManager(session, priced)
        usage = budget.record_usage(
            model="test/model",
            purpose="unit",
            input_tokens=1_000_000,
            output_tokens=0,
            reported_cost_usd=None,
        )
        assert usage.cost_confidence == CostConfidence.ESTIMATED.value
        assert usage.estimated_cost_usd == pytest.approx(1.0)


def test_month_usage_only_counts_current_month(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        session.add(
            ModelUsage(
                model="test/model",
                reported_cost_usd=1.0,
                cost_confidence=CostConfidence.REPORTED.value,
                created_at=datetime(2020, 1, 15, tzinfo=UTC),
            )
        )
        session.flush()
        budget = BudgetManager(session, ai_settings)
        assert budget.spent_usd() == (0.0, 0)
        assert budget.spent_usd(datetime(2020, 1, 20, tzinfo=UTC)) == (1.0, 0)


def test_threshold_cannot_exceed_monthly_limit() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ai_monthly_limit_usd=5.0,
            ai_stop_threshold_usd=6.0,
        )


def test_status_dict_is_rounded_and_safe(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        status = BudgetManager(session, ai_settings).status()
        data = status.as_dict()
        assert data["monthly_limit_usd"] == 5.0
        assert data["stop_threshold_usd"] == 4.5
        assert data["can_spend"] is True
        assert "api_key" not in data


def test_usage_rows_are_persisted(ai_settings: Settings, db: Database) -> None:
    with db.session() as session:
        BudgetManager(session, ai_settings).record_usage(
            model="test/model",
            purpose="unit",
            input_tokens=1,
            output_tokens=2,
            reported_cost_usd=0.01,
        )
    with db.session() as session:
        row = session.scalar(select(ModelUsage))
        assert row is not None
        assert row.purpose == "unit"
