from __future__ import annotations

from datetime import UTC, datetime

from project_signal.ai.budget import AIBudgetError
from project_signal.ai.client import AIResult
from project_signal.ai.schemas import ContextReport
from project_signal.ai.stages import (
    discover_connections,
    draft_editorial,
    generate_predictions,
    run_research_pipeline,
    skeptic_review,
)
from project_signal.config import Settings
from project_signal.db import Database
from project_signal.enums import (
    ConnectionStatus,
    HypothesisStatus,
    SignalStatus,
)
from project_signal.models import Hypothesis, ResearchReport

from .factories import make_signal


class FakeAI:
    def __init__(self, data: dict | None = None, *, raises: Exception | None = None) -> None:
        self.data = data
        self.raises = raises
        self.calls: list[str] = []

    def complete_json(self, *, purpose: str, messages, schema=None, **kwargs) -> AIResult:
        self.calls.append(purpose)
        if self.raises:
            raise self.raises
        return AIResult(
            data=self.data,
            model="test/model",
            input_tokens=10,
            output_tokens=10,
            attempts=1,
        )

    def close(self) -> None:
        pass


class ExplodingAI(FakeAI):
    def complete_json(self, **kwargs):  # type: ignore[override]
        raise AssertionError("AI must not be called")


def _context(signal) -> ContextReport:
    return ContextReport(summary=signal.summary, missing_information=["test"])


def test_dry_run_pipeline_builds_cited_draft(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        report = run_research_pipeline(session, settings, signal)
        assert report is not None
        assert report.status == "draft"
        assert report.signal_id == signal.id
        assert signal.status == SignalStatus.RESEARCHED.value
        assert "## Evidence and claims" in report.body_markdown
        assert "UNSUPPORTED" not in report.body_markdown
        assert "example.com" in report.body_markdown
        assert report.model_metadata_json["dry_run"] is True
        assert report.model_metadata_json["ai_runs"]


def test_pipeline_without_documents_is_insufficient(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session, text=None)
        # Remove the evidence link so the signal has no supporting document.
        signal.document_links.clear()
        session.flush()
        report = run_research_pipeline(session, settings, signal)
        assert report is not None
        assert report.status == "insufficient_evidence"
        assert signal.status != SignalStatus.RESEARCHED.value


def test_rejected_signal_is_not_researched(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(
            session, status=SignalStatus.REJECTED.value
        )
        report = run_research_pipeline(session, settings, signal)
        assert report is None


def test_budget_stop_still_produces_deterministic_report(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        client = FakeAI(raises=AIBudgetError("stop threshold reached"))
        report = run_research_pipeline(session, settings, signal, client=client)
        assert report is not None
        assert report.status == "draft"
        assert "stop threshold reached" in str(report.model_metadata_json["budget_stop"])
        assert "Pipeline stopped early" in report.body_markdown
        assert signal.status != SignalStatus.RESEARCHED.value


def test_editorial_requires_approved_hypothesis(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, source = make_signal(session)
        report = ResearchReport(
            signal_id=signal.id,
            title=signal.title,
            executive_summary="summary",
            body_markdown="body",
            status="draft",
            model_metadata_json={},
        )
        session.add(report)
        session.flush()
        rejected = Hypothesis(
            statement="Rejected hypothesis",
            status=HypothesisStatus.REJECTED.value,
            skeptic_json={"verdict": "contradicted"},
        )
        session.add(rejected)
        session.flush()
        docs = [(None, _document, source)]
        created = draft_editorial(
            session,
            settings,
            ExplodingAI(),
            signal,
            report,
            [rejected],
            docs,
            [],
        )
        assert created == []


def test_editorial_creates_drafts_for_plausible_hypothesis(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, document, source = make_signal(session)
        report = ResearchReport(
            signal_id=signal.id,
            title=signal.title,
            executive_summary="summary",
            body_markdown="body",
            status="draft",
            model_metadata_json={},
        )
        session.add(report)
        session.flush()
        hypothesis = Hypothesis(
            statement="A plausible explanation",
            status=HypothesisStatus.CANDIDATE.value,
            skeptic_json={"verdict": "plausible_but_unproven"},
        )
        session.add(hypothesis)
        session.flush()
        client = FakeAI(
            data={
                "drafts": [
                    {"style": "concise", "post_text": "Draft post for review."},
                    {"style": "analytical", "post_text": "Longer analysis."},
                ]
            }
        )
        created = draft_editorial(
            session,
            settings,
            client,
            signal,
            report,
            [hypothesis],
            [(None, document, source)],
            [],
        )
        assert len(created) == 2
        assert all(item.editorial_status == "draft" for item in created)
        assert created[0].source_links_json == [source.url]


def test_skeptic_contradiction_rejects_hypothesis(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        hypothesis = Hypothesis(statement="A claim")
        session.add(hypothesis)
        session.flush()
        client = FakeAI(
            data={
                "verdict": "contradicted",
                "strongest_counterargument": "The timeline does not line up.",
                "problems": ["No primary source"],
            }
        )
        review = skeptic_review(
            session, settings, client, signal, _context(signal), hypothesis, []
        )
        assert review is not None
        assert review.verdict == "contradicted"
        assert hypothesis.status == HypothesisStatus.REJECTED.value
        assert hypothesis.skeptic_json["strongest_counterargument"]


def test_connections_require_known_evidence_ids(settings: Settings, db: Database) -> None:
    with db.session() as session:
        first, first_doc, _source = make_signal(session)
        second, _second_doc, _source2 = make_signal(session, title="Second signal")
        proposal = {
            "connections": [
                {
                    "signal_ids": [str(first.id), str(second.id)],
                    "relationship": "Shared policy pressure",
                    "mechanism": "Both respond to export controls.",
                    "supporting_evidence_ids": ["00000000-0000-0000-0000-000000000000"],
                    "confidence_label": "low",
                    "rationale": "test",
                }
            ]
        }
        created = discover_connections(
            session, settings, FakeAI(data=proposal), first, [second], []
        )
        assert created == []

        proposal["connections"][0]["supporting_evidence_ids"] = [str(first_doc.id)]
        created = discover_connections(
            session, settings, FakeAI(data=proposal), first, [second], []
        )
        assert len(created) == 1
        assert created[0].status == ConnectionStatus.CANDIDATE.value
        assert "Mechanism:" in created[0].explanation


def test_connections_deduplicate_same_pair_in_one_batch(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        first, first_doc, _source = make_signal(session)
        second, _second_doc, _source2 = make_signal(session, title="Second signal")
        proposal = {
            "connections": [
                {
                    "signal_ids": [str(first.id), str(second.id)],
                    "relationship": "Shared policy pressure",
                    "mechanism": "Both respond to export controls.",
                    "supporting_evidence_ids": [str(first_doc.id)],
                    "confidence_label": "low",
                    "rationale": "test",
                },
                {
                    "signal_ids": [str(second.id), str(first.id)],
                    "relationship": "Same link restated",
                    "mechanism": "The same mechanism.",
                    "supporting_evidence_ids": [str(first_doc.id)],
                    "confidence_label": "low",
                    "rationale": "duplicate",
                },
            ]
        }
        created = discover_connections(
            session, settings, FakeAI(data=proposal), first, [second], []
        )
        assert len(created) == 1
        assert created[0].signal_a_id == min(first.id, second.id, key=str)


def test_connections_ignore_unknown_signals(settings: Settings, db: Database) -> None:
    with db.session() as session:
        first, first_doc, _source = make_signal(session)
        second, _second_doc, _source2 = make_signal(session, title="Second signal")
        proposal = {
            "connections": [
                {
                    "signal_ids": [str(first.id), "00000000-0000-0000-0000-000000000000"],
                    "relationship": "Shared pressure",
                    "mechanism": "A mechanism.",
                    "supporting_evidence_ids": [str(first_doc.id)],
                    "confidence_label": "low",
                }
            ]
        }
        created = discover_connections(
            session, settings, FakeAI(data=proposal), first, [second], []
        )
        assert created == []


def test_predictions_require_supported_hypothesis(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        hypothesis = Hypothesis(statement="H", status=HypothesisStatus.CANDIDATE.value)
        session.add(hypothesis)
        session.flush()
        assert (
            generate_predictions(
                session, settings, ExplodingAI(), signal, _context(signal), hypothesis, []
            )
            == []
        )

        hypothesis.status = HypothesisStatus.SUPPORTED.value
        client = FakeAI(
            data={
                "predictions": [
                    {
                        "prediction": "A measurable outcome",
                        "measurable_outcome": "metric",
                        "scope": "India",
                        "time_horizon": "6 months",
                        "causal_mechanism": "because",
                        "review_date": datetime.now(UTC).isoformat(),
                        "disconfirming_indicators": ["no change"],
                    }
                ]
            }
        )
        predictions = generate_predictions(
            session, settings, client, signal, _context(signal), hypothesis, []
        )
        assert len(predictions) == 1
        assert predictions[0].scope == "India"
        assert predictions[0].disconfirming_json == ["no change"]
