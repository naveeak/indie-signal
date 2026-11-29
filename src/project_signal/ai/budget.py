"""Hard AI budget enforcement.

The monthly cap is enforced in application code, not prompts. Usage is stored
in PostgreSQL so it survives restarts. Unknown provider cost is never treated
as free: a conservative reserve is charged and the row is marked ``unknown``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..dates import month_bounds_utc
from ..enums import CostConfidence
from ..models import ModelUsage


class AIError(RuntimeError):
    pass


class AIConfigurationError(AIError):
    pass


class AIBudgetError(AIError):
    pass


class BudgetExceeded(AIBudgetError):
    pass


@dataclass(frozen=True)
class BudgetStatus:
    month_start: datetime
    monthly_limit_usd: float
    stop_threshold_usd: float
    spent_usd: float
    remaining_usd: float
    unknown_cost_calls: int
    paid_calls_enabled: bool
    dry_run: bool
    can_spend: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "month_start": self.month_start.isoformat(),
            "monthly_limit_usd": round(self.monthly_limit_usd, 2),
            "stop_threshold_usd": round(self.stop_threshold_usd, 2),
            "spent_usd": round(self.spent_usd, 6),
            "remaining_usd": round(self.remaining_usd, 6),
            "unknown_cost_calls": self.unknown_cost_calls,
            "paid_calls_enabled": self.paid_calls_enabled,
            "dry_run": self.dry_run,
            "can_spend": self.can_spend,
            "warning": (
                "Some calls have unknown provider cost; a conservative reserve was charged."
                if self.unknown_cost_calls
                else None
            ),
        }


class BudgetManager:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    def month_usage(self, now: datetime | None = None) -> list[ModelUsage]:
        start, end = month_bounds_utc(now)
        return list(
            self._session.scalars(
                select(ModelUsage)
                .where(ModelUsage.created_at >= start)
                .where(ModelUsage.created_at < end)
            )
        )

    def spent_usd(self, now: datetime | None = None) -> tuple[float, int]:
        total = 0.0
        unknown = 0
        for usage in self.month_usage(now):
            if usage.reported_cost_usd is not None:
                total += max(0.0, usage.reported_cost_usd)
            elif usage.estimated_cost_usd is not None:
                total += max(0.0, usage.estimated_cost_usd)
            else:
                total += self._settings.ai_unknown_cost_reserve_usd
            if usage.cost_confidence == CostConfidence.UNKNOWN.value:
                unknown += 1
        return round(total, 6), unknown

    def status(self, now: datetime | None = None) -> BudgetStatus:
        start, _ = month_bounds_utc(now)
        spent, unknown = self.spent_usd(now)
        remaining = max(0.0, self._settings.ai_monthly_limit_usd - spent)
        can_spend = (
            self._settings.ai_paid_calls_enabled
            and not self._settings.ai_dry_run
            and spent < self._settings.ai_stop_threshold_usd
        )
        return BudgetStatus(
            month_start=start,
            monthly_limit_usd=self._settings.ai_monthly_limit_usd,
            stop_threshold_usd=self._settings.ai_stop_threshold_usd,
            spent_usd=spent,
            remaining_usd=remaining,
            unknown_cost_calls=unknown,
            paid_calls_enabled=self._settings.ai_paid_calls_enabled,
            dry_run=self._settings.ai_dry_run,
            can_spend=can_spend,
        )

    def assert_can_spend(self, estimated_cost_usd: float = 0.0) -> None:
        if not self._settings.ai_paid_calls_enabled or self._settings.ai_dry_run:
            raise AIBudgetError("paid AI calls are disabled by configuration")
        if not self._settings.ai_configured:
            raise AIConfigurationError(
                "OpenRouter key and both model IDs must be configured before paid calls"
            )
        status = self.status()
        if status.spent_usd >= self._settings.ai_stop_threshold_usd:
            raise BudgetExceeded(
                f"monthly AI stop threshold reached: ${status.spent_usd:.4f} spent, "
                f"stop at ${self._settings.ai_stop_threshold_usd:.2f}"
            )
        if status.spent_usd + max(0.0, estimated_cost_usd) >= self._settings.ai_stop_threshold_usd:
            raise BudgetExceeded("next estimated AI call would reach the monthly stop threshold")

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float | None:
        price_in = self._settings.ai_input_price_per_mtok
        price_out = self._settings.ai_output_price_per_mtok
        if price_in is None or price_out is None:
            return None
        return round(
            (input_tokens / 1_000_000.0) * price_in + (output_tokens / 1_000_000.0) * price_out,
            8,
        )

    def record_usage(
        self,
        *,
        model: str,
        purpose: str,
        input_tokens: int,
        output_tokens: int,
        reported_cost_usd: float | None,
        request_id: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> ModelUsage:
        reported = max(0.0, reported_cost_usd) if reported_cost_usd is not None else None
        estimated: float | None
        confidence: str
        if reported is not None:
            estimated = None
            confidence = CostConfidence.REPORTED.value
        else:
            estimated = self.estimate_cost(input_tokens, output_tokens)
            if estimated is not None and (input_tokens or output_tokens):
                confidence = CostConfidence.ESTIMATED.value
            else:
                estimated = self._settings.ai_unknown_cost_reserve_usd
                confidence = CostConfidence.UNKNOWN.value
        usage = ModelUsage(
            provider="openrouter",
            model=model,
            request_id=request_id,
            input_tokens=max(0, input_tokens),
            output_tokens=max(0, output_tokens),
            reported_cost_usd=reported,
            estimated_cost_usd=estimated,
            cost_confidence=confidence,
            purpose=purpose,
            metadata_json=metadata or {},
        )
        self._session.add(usage)
        self._session.flush()
        return usage
