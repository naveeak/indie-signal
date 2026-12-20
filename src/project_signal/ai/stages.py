"""Research pipeline stages.

A deterministic orchestrator calls specialised prompt-and-code stages. Every
model output is validated before storage. Rejected hypotheses cannot become
confident editorial claims, and no connection is stored without an explicit
mechanism and at least one evidence reference.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..dates import format_ist, parse_datetime
from ..discovery.ranking import CATEGORY_KEYWORDS, apply_scores, classify_topic
from ..discovery.signals import get_related_signals, signal_documents
from ..enums import (
    ConnectionStatus,
    HypothesisStatus,
    SignalStatus,
)
from ..logging import get_logger
from ..models import (
    Connection,
    Document,
    Hypothesis,
    PostCandidate,
    Prediction,
    ResearchReport,
    Signal,
    SignalDocument,
    Source,
)
from .budget import AIBudgetError, AIConfigurationError
from .client import AIProviderError, AIResult, OpenRouterClient
from .prompts import build_messages, prompt_fingerprint
from .schemas import (
    Claim,
    ConnectionBatch,
    ContextReport,
    EditorialSet,
    HypothesisSet,
    PredictionSet,
    SignalAssessment,
    SkepticReview,
    TimelineEntry,
)

logger = get_logger(__name__)

MAX_DOCUMENTS = 8
EXCERPT_CHARS = 2500


def _complete(
    client: OpenRouterClient,
    settings: Settings,
    *,
    purpose: str,
    prompt: str,
    payload: dict[str, Any],
    schema,
) -> AIResult | None:
    messages = build_messages(settings, prompt, payload)
    try:
        return client.complete_json(purpose=purpose, messages=messages, schema=schema)
    except AIBudgetError:
        raise
    except (AIProviderError, AIConfigurationError) as exc:
        logger.warning("ai_stage_failed", extra={"purpose": purpose, "error": str(exc)})
        return None


def _meta(purpose: str, result: AIResult | None) -> dict[str, Any]:
    if result is None:
        return {"purpose": purpose, "status": "error"}
    return {
        "purpose": purpose,
        "status": "dry_run" if result.dry_run else "ok",
        "reason": result.reason,
        "model": result.model,
        "usage_id": result.usage_id,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "attempts": result.attempts,
    }


def _doc_payload(link: SignalDocument | None, document: Document, source: Source) -> dict[str, Any]:
    return {
        "document_id": str(document.id),
        "source_id": str(source.id),
        "url": source.url,
        "domain": source.domain,
        "publisher": source.publisher,
        "source_type": source.source_type,
        "title": document.title,
        "published_at": document.published_at.isoformat() if document.published_at else None,
        "retrieved_at": document.retrieved_at.isoformat(),
        "content_hash": document.content_hash,
        "extraction_status": document.extraction_status,
        "relationship": link.relationship_type if link else "context",
        "excerpt": (document.extracted_text or "")[:EXCERPT_CHARS],
    }


def _signal_payload(signal: Signal) -> dict[str, Any]:
    return {
        "signal_id": str(signal.id),
        "title": signal.title,
        "summary": signal.summary,
        "category": signal.category,
        "first_seen_at": signal.first_seen_at.isoformat() if signal.first_seen_at else None,
        "event_date": signal.event_date.isoformat() if signal.event_date else None,
        "scores": {
            "significance": signal.significance_score,
            "novelty": signal.novelty_score,
            "evidence_quality": signal.evidence_quality_score,
            "strategic_relevance": signal.strategic_relevance_score,
            "connection_potential": signal.connection_potential_score,
            "underreported": signal.underreported_score,
            "total": signal.total_rank_score,
        },
    }


def collect_documents(
    session: Session, signal: Signal, related: list[Signal]
) -> list[tuple[SignalDocument | None, Document, Source]]:
    rows: list[tuple[SignalDocument | None, Document, Source]] = []
    seen: set[uuid.UUID] = set()
    for link, document, source in signal_documents(session, signal.id):
        if document.id not in seen:
            seen.add(document.id)
            rows.append((link, document, source))
    for rel in related:
        for link, document, source in signal_documents(session, rel.id):
            if document.id not in seen and len(rows) < MAX_DOCUMENTS * 2:
                seen.add(document.id)
                rows.append((link, document, source))
    return rows[:MAX_DOCUMENTS]


def deterministic_context(
    signal: Signal, docs: list[tuple[SignalDocument | None, Document, Source]]
) -> ContextReport:
    timeline: list[TimelineEntry] = []
    claims: list[Claim] = []
    for _link, document, _source in docs:
        source_id = str(document.id)
        if document.published_at:
            timeline.append(
                TimelineEntry(
                    date=document.published_at.isoformat(),
                    event=document.title or "Untitled document",
                    source_ids=[source_id],
                )
            )
        excerpt = (document.extracted_text or "").strip()
        if excerpt:
            claims.append(
                Claim(
                    text=excerpt[:400],
                    kind="unknown",
                    source_ids=[source_id],
                    passage=excerpt[:600],
                )
            )
    return ContextReport(
        summary=signal.summary or "Insufficient evidence for an AI-assisted context report.",
        timeline=timeline,
        claims=claims,
        missing_information=[
            "AI-assisted context research was not run (paid calls disabled, dry-run, or provider failure).",
            "This deterministic summary does not assert causal relationships.",
        ],
    )


def assess_signal(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    ai_meta: list[dict[str, Any]],
) -> Signal:
    docs = collect_documents(session, signal, [])
    payload = {
        "signal": _signal_payload(signal),
        "documents": [_doc_payload(link, doc, source) for link, doc, source in docs],
        "citation_instruction": "Use document_id values in source_ids. Do not invent sources.",
    }
    result = _complete(
        client,
        settings,
        purpose="signal_assessment",
        prompt="signal_hunter",
        payload=payload,
        schema=SignalAssessment,
    )
    ai_meta.append(_meta("signal_assessment", result))

    assessment_json = dict(signal.assessment_json or {})
    if result and result.data:
        assessment = SignalAssessment.model_validate(result.data)
        if assessment.title.strip():
            signal.title = assessment.title.strip()
        if assessment.event_description.strip():
            signal.summary = assessment.event_description.strip()
        topic = assessment.topic.strip().lower()
        signal.category = (
            topic
            if topic in CATEGORY_KEYWORDS
            else classify_topic(
                f"{topic} {assessment.event_description} {assessment.why_it_matters}"
            )[0]
        )
        event_date = parse_datetime(assessment.event_date)
        if event_date is not None:
            signal.event_date = event_date
        components = {
            "significance": assessment.significance,
            "novelty": assessment.novelty,
            "evidence_quality": assessment.evidence_quality,
            "strategic_relevance": signal.strategic_relevance_score,
            "connection_potential": signal.connection_potential_score,
            "underreported": signal.underreported_score,
        }
        ranking = dict(assessment_json.get("ranking") or {})
        ranking.update(
            {
                "model_scores": {
                    "significance": assessment.significance,
                    "novelty": assessment.novelty,
                    "evidence_quality": assessment.evidence_quality,
                },
                "model_confidence": assessment.confidence_label,
            }
        )
        apply_scores(signal, components, ranking)
        assessment_json = dict(signal.assessment_json or {})
        assessment_json["assessment"] = assessment.model_dump(mode="json")
        assessment_json["unknown"] = assessment.unknown
    else:
        assessment_json["ai_assessment"] = {
            "status": "dry_run" if result and result.dry_run else "unavailable",
            "reason": result.reason if result else "provider error",
        }
    signal.assessment_json = assessment_json
    return signal


def research_context(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    related: list[Signal],
    ai_meta: list[dict[str, Any]],
) -> ContextReport:
    docs = collect_documents(session, signal, related)
    payload = {
        "signal": _signal_payload(signal),
        "documents": [_doc_payload(link, doc, source) for link, doc, source in docs],
        "related_signals": [_signal_payload(item) for item in related],
        "citation_instruction": (
            "Use document_id values in source_ids and claim.source_ids. "
            "Separate verified facts, attributed claims, interpretations and unknowns."
        ),
    }
    result = _complete(
        client,
        settings,
        purpose="context_research",
        prompt="context_researcher",
        payload=payload,
        schema=ContextReport,
    )
    ai_meta.append(_meta("context_research", result))
    context = (
        ContextReport.model_validate(result.data)
        if result and result.data
        else deterministic_context(signal, docs)
    )
    assessment_json = dict(signal.assessment_json or {})
    assessment_json["context"] = context.model_dump(mode="json")
    signal.assessment_json = assessment_json
    return context


def discover_connections(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    related: list[Signal],
    ai_meta: list[dict[str, Any]],
) -> list[Connection]:
    if not related:
        return []
    docs = collect_documents(session, signal, related)
    payload = {
        "signal": _signal_payload(signal),
        "related_signals": [_signal_payload(item) for item in related],
        "documents": [_doc_payload(link, doc, source) for link, doc, source in docs],
        "rules": [
            "Only propose a connection with an explicit mechanism.",
            "Shared timing, shared entities or ideology alone are not sufficient.",
            "Include at least one supporting document_id.",
            "Return no connection when evidence does not support one.",
        ],
    }
    result = _complete(
        client,
        settings,
        purpose="connection_discovery",
        prompt="connection_finder",
        payload=payload,
        schema=ConnectionBatch,
    )
    ai_meta.append(_meta("connection_discovery", result))
    if not result or not result.data:
        return []

    batch = ConnectionBatch.model_validate(result.data)
    allowed_signals = {str(signal.id)} | {str(item.id) for item in related}
    allowed_docs = {str(doc.id) for _link, doc, _source in docs}
    created: list[Connection] = []
    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for proposal in batch.connections:
        ids = [value for value in proposal.signal_ids if value in allowed_signals]
        if len(set(ids)) < 2:
            logger.warning(
                "connection_rejected_unknown_signals", extra={"ids": proposal.signal_ids}
            )
            continue
        evidence = [value for value in proposal.supporting_evidence_ids if value in allowed_docs]
        if not evidence:
            logger.warning("connection_rejected_no_evidence", extra={"ids": ids})
            continue
        try:
            signal_ids = sorted({uuid.UUID(value) for value in ids}, key=str)
        except ValueError:
            continue
        for left, right in zip(signal_ids, signal_ids[1:], strict=False):
            pair = (left, right)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            existing = session.scalar(
                select(Connection).where(
                    Connection.signal_a_id == left, Connection.signal_b_id == right
                )
            )
            if existing is not None:
                continue
            explanation = (
                f"{proposal.relationship.strip()}. Mechanism: {proposal.mechanism.strip()}. "
                f"Rationale: {proposal.rationale.strip()}"
            )
            evidence_summary = (
                f"Supporting document IDs: {', '.join(evidence)}. "
                f"Contradictory evidence: {'; '.join(proposal.contradictory_evidence) or 'none noted'}. "
                f"Missing links: {'; '.join(proposal.missing_links) or 'none noted'}. "
                f"Alternative explanation: {proposal.alternative_explanation or 'none noted'}."
            )
            connection = Connection(
                signal_a_id=left,
                signal_b_id=right,
                explanation=explanation,
                evidence_summary=evidence_summary,
                confidence_label=proposal.confidence_label,
                status=ConnectionStatus.CANDIDATE.value,
            )
            session.add(connection)
            created.append(connection)
    if created:
        session.flush()
    return created


def generate_hypotheses(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    context: ContextReport,
    connections: list[Connection],
    ai_meta: list[dict[str, Any]],
) -> list[Hypothesis]:
    payload = {
        "signal": _signal_payload(signal),
        "context": context.model_dump(mode="json"),
        "connections": [
            {
                "id": str(item.id),
                "signal_a_id": str(item.signal_a_id),
                "signal_b_id": str(item.signal_b_id),
                "explanation": item.explanation,
                "confidence": item.confidence_label,
            }
            for item in connections
        ],
        "requirements": [
            "Provide competing explanations: conventional, alternative and contrarian where possible.",
            "Each hypothesis needs supporting and contradictory evidence, assumptions, missing information and a falsification test.",
            "If no falsification test is identified, say so explicitly.",
        ],
    }
    result = _complete(
        client,
        settings,
        purpose="hypothesis_generation",
        prompt="context_researcher",
        payload=payload,
        schema=HypothesisSet,
    )
    ai_meta.append(_meta("hypothesis_generation", result))
    if not result or not result.data:
        return []
    batch = HypothesisSet.model_validate(result.data)
    created: list[Hypothesis] = []
    for item in batch.hypotheses[:5]:
        if not item.statement.strip():
            continue
        falsification = item.falsification_test.strip() or (
            "No falsification test has been identified yet."
        )
        explanation = item.explanation.strip()
        if item.confidence_reason:
            explanation = f"{explanation}\n\nConfidence reason: {item.confidence_reason}".strip()
        hypothesis = Hypothesis(
            statement=item.statement.strip(),
            explanation=explanation,
            supporting_evidence_json=item.supporting_evidence,
            contradictory_evidence_json=item.contradictory_evidence,
            assumptions_json=item.assumptions,
            alternative_explanations_json=item.alternative_explanations,
            missing_information_json=item.missing_information,
            falsification_test=falsification,
            confidence_label=item.confidence_label,
            status=HypothesisStatus.CANDIDATE.value,
        )
        session.add(hypothesis)
        created.append(hypothesis)
    if created:
        session.flush()
    return created


def skeptic_review(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    context: ContextReport,
    hypothesis: Hypothesis,
    ai_meta: list[dict[str, Any]],
) -> SkepticReview | None:
    payload = {
        "signal": _signal_payload(signal),
        "context": context.model_dump(mode="json"),
        "hypothesis": {
            "hypothesis_id": str(hypothesis.id),
            "statement": hypothesis.statement,
            "explanation": hypothesis.explanation,
            "supporting_evidence": hypothesis.supporting_evidence_json,
            "contradictory_evidence": hypothesis.contradictory_evidence_json,
            "assumptions": hypothesis.assumptions_json,
            "missing_information": hypothesis.missing_information_json,
            "falsification_test": hypothesis.falsification_test,
        },
    }
    result = _complete(
        client,
        settings,
        purpose="skeptic_review",
        prompt="skeptic",
        payload=payload,
        schema=SkepticReview,
    )
    ai_meta.append(_meta("skeptic_review", result))
    if not result or not result.data:
        return None
    review = SkepticReview.model_validate(result.data)
    review.hypothesis_id = str(hypothesis.id)
    hypothesis.skeptic_json = review.model_dump(mode="json")
    status_map = {
        "supported": HypothesisStatus.SUPPORTED.value,
        "plausible_but_unproven": HypothesisStatus.CANDIDATE.value,
        "weak": HypothesisStatus.WEAK.value,
        "contradicted": HypothesisStatus.REJECTED.value,
        "insufficient_evidence": HypothesisStatus.UNRESOLVED.value,
    }
    hypothesis.status = status_map[review.verdict]
    return review


def generate_predictions(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    context: ContextReport,
    hypothesis: Hypothesis,
    ai_meta: list[dict[str, Any]],
) -> list[Prediction]:
    if hypothesis.status != HypothesisStatus.SUPPORTED.value:
        return []
    payload = {
        "signal": _signal_payload(signal),
        "context": context.model_dump(mode="json"),
        "hypothesis": {
            "hypothesis_id": str(hypothesis.id),
            "statement": hypothesis.statement,
            "falsification_test": hypothesis.falsification_test,
            "skeptic_review": hypothesis.skeptic_json,
        },
        "requirements": [
            "Only predict when there is a clear causal chain.",
            "Every prediction needs a measurable outcome, scope, time horizon, assumptions, review date and disconfirming indicators.",
            "Return no prediction if evidence is insufficient.",
        ],
    }
    result = _complete(
        client,
        settings,
        purpose="prediction",
        prompt="prediction",
        payload=payload,
        schema=PredictionSet,
    )
    ai_meta.append(_meta("prediction", result))
    if not result or not result.data:
        return []
    batch = PredictionSet.model_validate(result.data)
    created: list[Prediction] = []
    for item in batch.predictions[:3]:
        review_date = parse_datetime(item.review_date)
        if not (
            item.prediction.strip()
            and item.measurable_outcome.strip()
            and item.time_horizon.strip()
            and item.disconfirming_indicators
            and review_date is not None
        ):
            logger.warning("prediction_rejected_incomplete", extra={"text": item.prediction[:120]})
            continue
        prediction = Prediction(
            hypothesis_id=hypothesis.id,
            prediction=item.prediction.strip(),
            measurable_outcome=item.measurable_outcome.strip(),
            scope=item.scope.strip(),
            causal_mechanism=item.causal_mechanism.strip(),
            time_horizon=item.time_horizon.strip(),
            review_date=review_date,
            assumptions_json=item.assumptions,
            disconfirming_json=item.disconfirming_indicators,
            confidence_label=item.confidence_label,
        )
        session.add(prediction)
        created.append(prediction)
    if created:
        session.flush()
    return created


def _source_line(document: Document, source: Source) -> str:
    published = format_ist(document.published_at)
    retrieved = format_ist(document.retrieved_at)
    title = document.title or source.url
    return (
        f"- [{title}]({source.url}) — {source.publisher or source.domain}; "
        f"published: {published}; retrieved: {retrieved}; "
        f"status: {document.extraction_status}"
    )


def build_report(
    session: Session,
    settings: Settings,
    signal: Signal,
    context: ContextReport,
    connections: list[Connection],
    hypotheses: list[Hypothesis],
    predictions: list[Prediction],
    docs: list[tuple[SignalDocument | None, Document, Source]],
    ai_meta: list[dict[str, Any]],
    *,
    stopped: str | None = None,
) -> ResearchReport:
    source_map = {str(document.id): (document, source) for _link, document, source in docs}
    source_lines = [_source_line(document, source) for _link, document, source in docs]
    source_links = list(dict.fromkeys(source.url for _link, _document, source in docs))

    claim_lines: list[str] = []
    supported_claims = 0
    for claim in context.claims:
        refs = [source_map[value] for value in claim.source_ids if value in source_map]
        if refs:
            supported_claims += 1
            citations = ", ".join(
                f"[{document.title or source.domain}]({source.url})" for document, source in refs
            )
            claim_lines.append(f"- **{claim.kind}** — {claim.text} — {citations}")
        else:
            claim_lines.append(f"- **UNSUPPORTED (excluded)** — {claim.text}")

    timeline_lines = []
    for entry in context.timeline:
        refs = [source_map[value] for value in entry.source_ids if value in source_map]
        citations = ", ".join(
            f"[{document.title or source.domain}]({source.url})" for document, source in refs
        )
        timeline_lines.append(
            f"- **{entry.date or 'date unknown'}** — {entry.event}"
            + (f" — {citations}" if citations else "")
        )

    connection_lines = []
    for connection in connections:
        connection_lines.append(
            f"- **{connection.confidence_label}** — {connection.explanation}\n"
            f"  - Evidence: {connection.evidence_summary}\n"
            f"  - Status: {connection.status}"
        )

    hypothesis_lines = []
    for index, hypothesis in enumerate(hypotheses, start=1):
        skeptic = hypothesis.skeptic_json or {}
        hypothesis_lines.append(
            f"### H{index}: {hypothesis.statement}\n"
            f"- Confidence: **{hypothesis.confidence_label}**\n"
            f"- Explanation: {hypothesis.explanation or 'none provided'}\n"
            f"- Supporting evidence: {'; '.join(map(str, hypothesis.supporting_evidence_json)) or 'none listed'}\n"
            f"- Contradictory evidence: {'; '.join(map(str, hypothesis.contradictory_evidence_json)) or 'none listed'}\n"
            f"- Assumptions: {'; '.join(map(str, hypothesis.assumptions_json)) or 'none listed'}\n"
            f"- Alternative explanations: {'; '.join(map(str, hypothesis.alternative_explanations_json)) or 'none listed'}\n"
            f"- Missing information: {'; '.join(map(str, hypothesis.missing_information_json)) or 'none listed'}\n"
            f"- Falsification test: {hypothesis.falsification_test}\n"
            f"- Skeptic verdict: **{skeptic.get('verdict', 'not reviewed')}**"
            + (
                f" — {skeptic.get('strongest_counterargument')}"
                if skeptic.get("strongest_counterargument")
                else ""
            )
        )

    prediction_lines = []
    for prediction in predictions:
        prediction_lines.append(
            f"- {prediction.prediction}\n"
            f"  - Measurable outcome: {prediction.measurable_outcome}\n"
            f"  - Scope: {prediction.scope or 'not specified'}\n"
            f"  - Time horizon: {prediction.time_horizon}\n"
            f"  - Review date: {format_ist(prediction.review_date)}\n"
            f"  - Causal mechanism: {prediction.causal_mechanism or 'not specified'}\n"
            f"  - Assumptions: {'; '.join(map(str, prediction.assumptions_json)) or 'none listed'}\n"
            f"  - Disconfirming indicators: {'; '.join(map(str, prediction.disconfirming_json)) or 'none listed'}\n"
            f"  - Confidence: **{prediction.confidence_label}**"
        )

    limitations = list(context.missing_information)
    if stopped:
        limitations.append(f"Pipeline stopped early: {stopped}")
    if not hypotheses:
        limitations.append(
            "No validated hypotheses were generated. Treat this as insufficient evidence for causal claims."
        )
    if not predictions:
        limitations.append("No predictions met the evidence and measurability requirements.")

    executive_summary = context.summary or signal.summary or "Insufficient evidence."
    status = "draft" if supported_claims > 0 else "insufficient_evidence"
    body = "\n".join(
        [
            f"# {signal.title}",
            "",
            f"**Status:** {status}",
            f"**Generated:** {format_ist(datetime.now(UTC))}",
            f"**Signal category:** {signal.category}",
            "",
            "> Facts, attributed claims, interpretations, hypotheses and predictions are labelled separately. "
            "Confidence labels are analyst estimates, not calibrated probabilities.",
            "",
            "## Executive summary",
            executive_summary,
            "",
            "## Timeline",
            "\n".join(timeline_lines) or "No dated evidence was available.",
            "",
            "## Evidence and claims",
            "\n".join(claim_lines)
            or "Insufficient evidence: no claims could be tied to a stored source.",
            "",
            "## Connections",
            "\n".join(connection_lines)
            or "No evidence-backed connection met the mechanism and citation requirements.",
            "",
            "## Hypotheses",
            "\n\n".join(hypothesis_lines) or "No validated hypotheses.",
            "",
            "## Predictions",
            "\n".join(prediction_lines) or "No predictions met the required format.",
            "",
            "## Missing information and limitations",
            "\n".join(f"- {item}" for item in limitations) or "- None recorded.",
            "",
            "## Sources",
            "\n".join(source_lines) or "No stored sources.",
        ]
    )
    report = ResearchReport(
        signal_id=signal.id,
        title=signal.title,
        executive_summary=executive_summary,
        body_markdown=body,
        status=status,
        model_metadata_json={
            "ai_runs": ai_meta,
            "prompt_fingerprints": {
                name: prompt_fingerprint(settings, name)
                for name in (
                    "signal_hunter",
                    "context_researcher",
                    "connection_finder",
                    "skeptic",
                    "prediction",
                    "editorial_writer",
                )
            },
            "generated_at": datetime.now(UTC).isoformat(),
            "dry_run": settings.ai_dry_run or not settings.ai_paid_calls_enabled,
            "stopped": stopped,
            "source_links": source_links,
        },
    )
    session.add(report)
    session.flush()
    for hypothesis in hypotheses:
        hypothesis.report_id = report.id
    return report


def draft_editorial(
    session: Session,
    settings: Settings,
    client: OpenRouterClient,
    signal: Signal,
    report: ResearchReport,
    hypotheses: list[Hypothesis],
    docs: list[tuple[SignalDocument | None, Document, Source]],
    ai_meta: list[dict[str, Any]],
) -> list[PostCandidate]:
    approved = [
        item
        for item in hypotheses
        if item.status in {HypothesisStatus.SUPPORTED.value, HypothesisStatus.CANDIDATE.value}
        and (item.skeptic_json or {}).get("verdict") in {"supported", "plausible_but_unproven"}
    ]
    if not approved:
        return []
    payload = {
        "signal": _signal_payload(signal),
        "approved_report": {
            "title": report.title,
            "executive_summary": report.executive_summary,
            "body_markdown": report.body_markdown,
        },
        "approved_hypotheses": [
            {
                "statement": item.statement,
                "confidence": item.confidence_label,
                "falsification_test": item.falsification_test,
                "skeptic_verdict": (item.skeptic_json or {}).get("verdict"),
            }
            for item in approved
        ],
        "source_links": list(dict.fromkeys(source.url for _link, _doc, source in docs)),
        "rules": [
            "Use only claims supported by the approved report.",
            "Do not add facts, actors, motives or causal links.",
            "Do not present hypotheses as established facts.",
            "These are drafts for human review; never publish.",
        ],
    }
    result = _complete(
        client,
        settings,
        purpose="editorial",
        prompt="editorial_writer",
        payload=payload,
        schema=EditorialSet,
    )
    ai_meta.append(_meta("editorial", result))
    if not result or not result.data:
        return []
    batch = EditorialSet.model_validate(result.data)
    links = list(dict.fromkeys(source.url for _link, _doc, source in docs))
    created: list[PostCandidate] = []
    for draft in batch.drafts:
        if not draft.post_text.strip():
            continue
        existing = session.scalar(
            select(PostCandidate).where(
                PostCandidate.report_id == report.id, PostCandidate.style == draft.style
            )
        )
        if existing is not None:
            continue
        candidate = PostCandidate(
            report_id=report.id,
            style=draft.style,
            post_text=draft.post_text.strip(),
            source_links_json=links,
            editorial_status="draft",
        )
        session.add(candidate)
        created.append(candidate)
    if created:
        session.flush()
    return created


def run_research_pipeline(
    session: Session,
    settings: Settings,
    signal: Signal,
    *,
    client: OpenRouterClient | None = None,
    related: list[Signal] | None = None,
) -> ResearchReport | None:
    if signal.status == SignalStatus.REJECTED.value:
        logger.info("research_skipped_rejected", extra={"signal_id": str(signal.id)})
        return None

    owned = client is None
    ai = client or OpenRouterClient(settings, session)
    ai_meta: list[dict[str, Any]] = []
    context: ContextReport | None = None
    connections: list[Connection] = []
    hypotheses: list[Hypothesis] = []
    predictions: list[Prediction] = []
    stopped: str | None = None
    docs: list[tuple[SignalDocument | None, Document, Source]] = []
    try:
        try:
            assess_signal(session, settings, ai, signal, ai_meta)
            if related is None:
                related = get_related_signals(session, signal)
            docs = collect_documents(session, signal, related)
            context = research_context(session, settings, ai, signal, related, ai_meta)
            connections = discover_connections(session, settings, ai, signal, related, ai_meta)
            hypotheses = generate_hypotheses(
                session, settings, ai, signal, context, connections, ai_meta
            )
            for hypothesis in hypotheses:
                skeptic_review(session, settings, ai, signal, context, hypothesis, ai_meta)
                if hypothesis.status == HypothesisStatus.SUPPORTED.value:
                    predictions.extend(
                        generate_predictions(
                            session, settings, ai, signal, context, hypothesis, ai_meta
                        )
                    )
        except AIBudgetError as exc:
            stopped = str(exc)
            logger.warning(
                "research_budget_stop",
                extra={"signal_id": str(signal.id), "error": stopped},
            )

        if context is None:
            if not docs:
                docs = collect_documents(session, signal, related or [])
            context = deterministic_context(signal, docs)

        report = build_report(
            session,
            settings,
            signal,
            context,
            connections,
            hypotheses,
            predictions,
            docs,
            ai_meta,
            stopped=stopped,
        )
        if report.status != "insufficient_evidence" and not stopped:
            draft_editorial(session, settings, ai, signal, report, hypotheses, docs, ai_meta)
            report.model_metadata_json = {
                **(report.model_metadata_json or {}),
                "ai_runs": ai_meta,
            }
            signal.status = SignalStatus.RESEARCHED.value
        if stopped:
            report.model_metadata_json = {
                **(report.model_metadata_json or {}),
                "budget_stop": stopped,
            }
        return report
    finally:
        if owned:
            ai.close()
