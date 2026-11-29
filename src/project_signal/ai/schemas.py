"""Pydantic schemas for model output.

Model output is untrusted until it validates. Invalid JSON or invalid shapes
are rejected and retried a bounded number of times by the client; they are
never written to the database as if they were facts.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Confidence = Literal["low", "medium", "high"]
ClaimKind = Literal[
    "verified_fact",
    "attributed_claim",
    "interpretation",
    "hypothesis",
    "prediction",
    "unknown",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


def _clamp(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str):
            if item.strip():
                result.append(item.strip())
        elif isinstance(item, dict):
            for key in ("name", "text", "id", "title", "statement"):
                if isinstance(item.get(key), str) and item[key].strip():
                    result.append(item[key].strip())
                    break
        elif item is not None:
            result.append(str(item))
    return result


class SignalAssessment(StrictModel):
    title: str
    event_description: str = ""
    actors: list[str] = Field(default_factory=list)
    topic: str = "other"
    event_date: str | None = None
    why_it_matters: str = ""
    novelty: float = 0.0
    significance: float = 0.0
    evidence_quality: float = 0.0
    unknown: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    confidence_label: Confidence = "low"

    @field_validator("actors", "unknown", "source_ids", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)

    @field_validator("novelty", "significance", "evidence_quality", mode="before")
    @classmethod
    def _scores(cls, value: Any) -> float:
        return _clamp(value)


class Claim(StrictModel):
    text: str
    kind: ClaimKind = "unknown"
    source_ids: list[str] = Field(default_factory=list)
    passage: str | None = None

    @field_validator("source_ids", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> list[str]:
        return _string_list(value)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value: Any) -> str:
        allowed = {
            "verified_fact",
            "attributed_claim",
            "interpretation",
            "hypothesis",
            "prediction",
            "unknown",
        }
        return value if value in allowed else "unknown"


class TimelineEntry(StrictModel):
    date: str | None = None
    event: str
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("source_ids", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> list[str]:
        return _string_list(value)


class ContextReport(StrictModel):
    summary: str = ""
    timeline: list[TimelineEntry] = Field(default_factory=list)
    actors: list[str] = Field(default_factory=list)
    incentives: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    primary_sources: list[str] = Field(default_factory=list)
    corroboration: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)

    @field_validator(
        "actors",
        "incentives",
        "constraints",
        "primary_sources",
        "corroboration",
        "contradictory_evidence",
        "missing_information",
        mode="before",
    )
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)


class ConnectionProposal(StrictModel):
    signal_ids: list[str] = Field(default_factory=list)
    relationship: str = ""
    mechanism: str = ""
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    missing_links: list[str] = Field(default_factory=list)
    alternative_explanation: str = ""
    confidence_label: Confidence = "low"
    rationale: str = ""

    @field_validator(
        "signal_ids",
        "supporting_evidence_ids",
        "contradictory_evidence",
        "missing_links",
        mode="before",
    )
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)

    @model_validator(mode="after")
    def _needs_two_signals(self) -> ConnectionProposal:
        if len(set(self.signal_ids)) < 2:
            raise ValueError("a connection needs at least two distinct signal IDs")
        if not self.mechanism.strip():
            raise ValueError("a connection needs an explicit mechanism")
        return self


class ConnectionBatch(StrictModel):
    connections: list[ConnectionProposal] = Field(default_factory=list)


class HypothesisItem(StrictModel):
    statement: str
    explanation: str = ""
    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    alternative_explanations: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    falsification_test: str = ""
    confidence_label: Confidence = "low"
    confidence_reason: str = ""

    @field_validator(
        "supporting_evidence",
        "contradictory_evidence",
        "assumptions",
        "alternative_explanations",
        "missing_information",
        mode="before",
    )
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)


class HypothesisSet(StrictModel):
    hypotheses: list[HypothesisItem] = Field(default_factory=list)


class SkepticReview(StrictModel):
    hypothesis_id: str | None = None
    verdict: Literal[
        "supported",
        "plausible_but_unproven",
        "weak",
        "contradicted",
        "insufficient_evidence",
    ] = "insufficient_evidence"
    strongest_counterargument: str = ""
    evidence_that_would_change: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)

    @field_validator("evidence_that_would_change", "problems", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)

    @field_validator("verdict", mode="before")
    @classmethod
    def _verdict(cls, value: Any) -> str:
        allowed = {
            "supported",
            "plausible_but_unproven",
            "weak",
            "contradicted",
            "insufficient_evidence",
        }
        return value if value in allowed else "insufficient_evidence"


class PredictionItem(StrictModel):
    prediction: str
    measurable_outcome: str = ""
    scope: str = ""
    time_horizon: str = ""
    assumptions: list[str] = Field(default_factory=list)
    causal_mechanism: str = ""
    confidence_label: Confidence = "low"
    confidence_reason: str = ""
    review_date: str | None = None
    disconfirming_indicators: list[str] = Field(default_factory=list)

    @field_validator("assumptions", "disconfirming_indicators", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _string_list(value)


class PredictionSet(StrictModel):
    predictions: list[PredictionItem] = Field(default_factory=list)


class EditorialDraft(StrictModel):
    style: Literal["analytical", "contrarian", "concise"] = "analytical"
    post_text: str
    key_uncertainty: str = ""

    @field_validator("style", mode="before")
    @classmethod
    def _style(cls, value: Any) -> str:
        mapping = {
            "analytical": "analytical",
            "contrarian": "contrarian",
            "concise": "concise",
            "provocative": "concise",
            "concise/provocative": "concise",
        }
        return mapping.get(str(value).lower().strip(), "analytical")


class EditorialSet(StrictModel):
    drafts: list[EditorialDraft] = Field(default_factory=list)
