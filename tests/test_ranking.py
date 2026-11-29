from __future__ import annotations

import pytest

from project_signal.discovery.ranking import (
    WEIGHTS,
    apply_scores,
    clamp,
    classify_topic,
    compute_total,
    heuristic_scores,
    keyword_hits,
)
from project_signal.enums import SourceType
from project_signal.models import Document, Signal, Source

from .factories import days_ago


def _document(text: str, *, title: str = "", age_days: float = 0.0) -> Document:
    now = days_ago(age_days)
    return Document(
        source_id=None,  # type: ignore[arg-type]
        title=title,
        retrieved_at=now,
        published_at=now,
        content_hash="x" * 64,
        extracted_text=text,
        extraction_status="extracted",
        metadata_json={},
    )


def _source(source_type: str = SourceType.NEWS.value) -> Source:
    return Source(
        url="https://example.com/a",
        domain="example.com",
        publisher="Example",
        source_type=source_type,
    )


def test_weights_are_a_normalised_prioritisation_scheme() -> None:
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)
    assert set(WEIGHTS) == {
        "significance",
        "novelty",
        "evidence_quality",
        "strategic_relevance",
        "connection_potential",
        "underreported",
    }


def test_clamp_bounds() -> None:
    assert clamp(-1.0) == 0.0
    assert clamp(2.0) == 1.0
    assert clamp(0.4) == 0.4


def test_keyword_hits_use_word_boundaries() -> None:
    hits = keyword_hits("India and Indian policy; india again", ("india",))
    assert hits == {"india": 2}


def test_classify_topic_picks_strongest_category() -> None:
    category, scores = classify_topic(
        "India announced a semiconductor export controls and chip policy."
    )
    assert category == "ai_semiconductors_technology"
    assert scores


def test_classify_topic_falls_back_to_other() -> None:
    assert classify_topic("A local weather report.") == ("other", {})


def test_heuristic_scores_are_bounded_and_explained() -> None:
    document = _document(
        "India announced semiconductor export controls and a new chip supply chain policy. "
        "The United States and China responded with tariffs and industrial policy. "
        "Energy security and critical minerals were also discussed."
    )
    components, explanation = heuristic_scores(document, _source(), now=days_ago(0))
    for value in components.values():
        assert 0.0 <= value <= 1.0
    assert explanation["method"] == "deterministic_heuristic_v1"
    assert explanation["total"] == compute_total(components)
    assert "not a probability" in str(explanation["note"])


def test_official_source_scores_higher_than_social() -> None:
    text = "India announced a semiconductor policy with export controls."
    document = _document(text)
    official, _ = heuristic_scores(document, _source(SourceType.OFFICIAL.value))
    social, _ = heuristic_scores(document, _source(SourceType.SOCIAL.value))
    assert official["significance"] > social["significance"]
    assert official["evidence_quality"] > social["evidence_quality"]


def test_older_documents_rank_lower_on_novelty() -> None:
    text = "India announced a semiconductor policy with export controls."
    fresh, _ = heuristic_scores(_document(text, age_days=0), _source(), now=days_ago(0))
    stale, _ = heuristic_scores(_document(text, age_days=30), _source(), now=days_ago(0))
    assert fresh["novelty"] > stale["novelty"]
    assert fresh["strategic_relevance"] > stale["strategic_relevance"]


def test_duplicate_count_lowers_novelty_and_underreported() -> None:
    text = "India announced a semiconductor policy with export controls."
    unique, _ = heuristic_scores(_document(text), _source(), duplicate_count=0)
    duplicated, _ = heuristic_scores(_document(text), _source(), duplicate_count=3)
    assert duplicated["novelty"] < unique["novelty"]
    assert duplicated["underreported"] < unique["underreported"]


def test_apply_scores_sets_columns_and_keeps_explanation() -> None:
    signal = Signal(title="t", summary="s", category="other", assessment_json={"existing": 1})
    components = {
        "significance": 0.9,
        "novelty": 0.8,
        "evidence_quality": 0.7,
        "strategic_relevance": 0.6,
        "connection_potential": 0.5,
        "underreported": 0.4,
    }
    apply_scores(signal, components, {"method": "test"})
    assert signal.significance_score == pytest.approx(0.9)
    assert signal.underreported_score == pytest.approx(0.4)
    assert signal.total_rank_score == compute_total(components)
    assert signal.assessment_json["existing"] == 1
    assert signal.assessment_json["ranking"]["method"] == "test"


def test_apply_scores_clamps_out_of_range_values() -> None:
    signal = Signal(title="t", summary="s", category="other", assessment_json={})
    apply_scores(signal, {"significance": 5.0}, {})
    assert signal.significance_score == 1.0
