"""Transparent deterministic ranking.

The weights mirror ``docs/ARCHITECTURE.md``. Scores are prioritisation
heuristics, not truth or probability estimates, and every component is stored
alongside an explanation so a human can audit the ordering.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime

from ..dates import ensure_utc
from ..enums import SourceType
from ..models import Document, Signal, Source

WEIGHTS: dict[str, float] = {
    "significance": 0.25,
    "novelty": 0.20,
    "evidence_quality": 0.25,
    "strategic_relevance": 0.15,
    "connection_potential": 0.10,
    "underreported": 0.05,
}

SOURCE_QUALITY: dict[str, float] = {
    SourceType.OFFICIAL.value: 0.95,
    SourceType.ACADEMIC.value: 0.90,
    SourceType.DATASET.value: 0.85,
    SourceType.THINK_TANK.value: 0.72,
    SourceType.NEWS.value: 0.60,
    SourceType.SOCIAL.value: 0.20,
}

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "international_relations": (
        "diplomacy",
        "treaty",
        "summit",
        "foreign minister",
        "ambassador",
        "bilateral",
        "multilateral",
    ),
    "india_south_asia": (
        "india",
        "delhi",
        "modi",
        "pakistan",
        "bangladesh",
        "sri lanka",
        "nepal",
        "south asia",
    ),
    "us_china_russia_europe": (
        "united states",
        "china",
        "russia",
        "european union",
        "washington",
        "beijing",
        "moscow",
        "brussels",
    ),
    "middle_east_africa": (
        "middle east",
        "africa",
        "israel",
        "iran",
        "saudi",
        "gulf",
        "nigeria",
        "egypt",
    ),
    "manufacturing_supply_chains": (
        "supply chain",
        "manufacturing",
        "reshoring",
        "factory",
        "logistics",
        "port",
        "shipping",
    ),
    "ai_semiconductors_technology": (
        "artificial intelligence",
        "semiconductor",
        "chip",
        "export controls",
        "technology policy",
        "data centre",
        "quantum",
    ),
    "trade_sanctions_industrial_policy": (
        "tariff",
        "sanction",
        "trade",
        "industrial policy",
        "subsidy",
        "export ban",
        "wto",
    ),
    "energy_critical_minerals": (
        "energy",
        "oil",
        "gas",
        "lng",
        "pipeline",
        "critical minerals",
        "lithium",
        "cobalt",
        "rare earth",
        "grid",
    ),
    "finance_currencies_debt": (
        "central bank",
        "interest rate",
        "currency",
        "debt",
        "bond",
        "inflation",
        "imf",
        "bank",
    ),
    "defence_security": (
        "defence",
        "defense",
        "military",
        "arms",
        "missile",
        "procurement",
        "navy",
        "air force",
    ),
    "institutions_lobbying_influence": (
        "lobbying",
        "influence",
        "institution",
        "parliament",
        "election",
        "regulation",
        "court",
    ),
}

STRATEGIC_TERMS = (
    "export controls",
    "sanctions",
    "tariff",
    "supply chain",
    "critical minerals",
    "semiconductor",
    "central bank",
    "defence",
    "energy security",
    "industrial policy",
    "sovereign debt",
    "rare earth",
)

COUNTRY_TERMS = (
    "india",
    "china",
    "united states",
    "russia",
    "european union",
    "japan",
    "south korea",
    "germany",
    "france",
    "united kingdom",
    "saudi arabia",
    "iran",
    "israel",
    "brazil",
    "indonesia",
    "vietnam",
    "australia",
    "canada",
    "mexico",
    "turkey",
)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def keyword_hits(text: str, keywords: tuple[str, ...]) -> dict[str, int]:
    lower = (text or "").lower()
    hits: dict[str, int] = {}
    for keyword in keywords:
        count = len(re.findall(rf"\b{re.escape(keyword.lower())}\b", lower))
        if count:
            hits[keyword] = count
    return hits


def classify_topic(text: str) -> tuple[str, dict[str, int]]:
    scores: dict[str, int] = {}
    for category, keywords in CATEGORY_KEYWORDS.items():
        hits = keyword_hits(text, keywords)
        if hits:
            scores[category] = sum(hits.values())
    if not scores:
        return "other", {}
    category = max(scores, key=lambda key: scores[key])
    return category, scores


def compute_total(components: Mapping[str, float]) -> float:
    total = sum(WEIGHTS[name] * clamp(components.get(name, 0.0)) for name in WEIGHTS)
    return round(clamp(total), 4)


def heuristic_scores(
    document: Document,
    source: Source | None,
    *,
    duplicate_count: int = 0,
    now: datetime | None = None,
) -> tuple[dict[str, float], dict[str, object]]:
    now = ensure_utc(now or datetime.now(UTC))
    text = document.extracted_text or ""
    title = document.title or ""
    combined = f"{title}\n{text}"
    quality = SOURCE_QUALITY.get(source.source_type if source else "", 0.40)

    reference = document.published_at or document.retrieved_at
    age_days = max(0.0, (now - ensure_utc(reference)).total_seconds() / 86400)
    recency = clamp(1.0 - age_days / 14.0)

    category, topic_scores = classify_topic(combined)
    strategic_hits = keyword_hits(combined, STRATEGIC_TERMS)
    strategic = clamp(len(strategic_hits) / 4.0)
    country_hits = keyword_hits(combined, COUNTRY_TERMS)
    topic_diversity = clamp(len(topic_scores) / 3.0)

    text_quality = clamp(len(text) / 2500.0)
    significance = clamp(0.55 * quality + 0.30 * strategic + 0.15 * recency)
    novelty = clamp(recency * (0.6 + 0.4 / (1 + duplicate_count)))
    evidence_quality = clamp(0.6 * quality + 0.4 * text_quality)
    strategic_relevance = clamp(0.6 * strategic + 0.4 * recency)
    connection_potential = clamp(
        0.5 * topic_diversity + 0.3 * clamp(len(country_hits) / 3.0) + 0.2 * quality
    )
    underreported = clamp((1.0 / (1 + duplicate_count)) * (0.5 + 0.5 * quality))

    components = {
        "significance": round(significance, 4),
        "novelty": round(novelty, 4),
        "evidence_quality": round(evidence_quality, 4),
        "strategic_relevance": round(strategic_relevance, 4),
        "connection_potential": round(connection_potential, 4),
        "underreported": round(underreported, 4),
    }
    explanation: dict[str, object] = {
        "method": "deterministic_heuristic_v1",
        "weights": WEIGHTS,
        "category": category,
        "category_scores": topic_scores,
        "strategic_terms": strategic_hits,
        "countries": country_hits,
        "source_quality": quality,
        "duplicate_count": duplicate_count,
        "age_days": round(age_days, 2),
        "total": compute_total(components),
        "note": "Prioritisation heuristic, not a probability or truth score.",
    }
    return components, explanation


def apply_scores(
    signal: Signal, components: Mapping[str, float], explanation: dict[str, object]
) -> None:
    signal.significance_score = clamp(components.get("significance", 0.0))
    signal.novelty_score = clamp(components.get("novelty", 0.0))
    signal.evidence_quality_score = clamp(components.get("evidence_quality", 0.0))
    signal.strategic_relevance_score = clamp(components.get("strategic_relevance", 0.0))
    signal.connection_potential_score = clamp(components.get("connection_potential", 0.0))
    signal.underreported_score = clamp(components.get("underreported", 0.0))
    signal.total_rank_score = compute_total(components)
    merged = dict(signal.assessment_json or {})
    merged["ranking"] = explanation
    signal.assessment_json = merged
