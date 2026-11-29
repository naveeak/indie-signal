"""Candidate-signal generation and related-signal retrieval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..enums import EvidenceRelationship, ExtractionStatus, SignalStatus
from ..logging import get_logger
from ..models import Document, Signal, SignalDocument, Source
from .ranking import apply_scores, heuristic_scores

logger = get_logger(__name__)

CANDIDATE_STATUSES = (
    ExtractionStatus.EXTRACTED.value,
    ExtractionStatus.FETCHED.value,
    ExtractionStatus.METADATA_ONLY.value,
)


def duplicate_count_for_hash(session: Session, digest: str) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(Document).where(Document.content_hash == digest)
        )
        or 0
    )


def create_signal_from_document(
    session: Session,
    document: Document,
    source: Source | None,
    *,
    duplicate_count: int = 0,
    status: str = SignalStatus.NEW.value,
    now: datetime | None = None,
) -> Signal | None:
    existing_link = session.scalar(
        select(SignalDocument).where(SignalDocument.document_id == document.id)
    )
    if existing_link is not None:
        return None

    components, explanation = heuristic_scores(
        document, source, duplicate_count=duplicate_count, now=now
    )
    text = document.extracted_text or ""
    collector_summary = str(document.metadata_json.get("collector_summary") or "")
    summary = (text[:600] if text else collector_summary[:600]).strip()
    title = (document.title or summary[:120] or "Untitled document").strip()

    signal = Signal(
        title=title,
        summary=summary,
        category=str(explanation["category"]),
        first_seen_at=document.published_at or document.retrieved_at,
        event_date=document.published_at,
        status=status,
        assessment_json={},
    )
    apply_scores(signal, components, explanation)
    session.add(signal)
    session.flush()

    session.add(
        SignalDocument(
            signal_id=signal.id,
            document_id=document.id,
            relationship_type=EvidenceRelationship.PRIMARY.value,
            passage_or_excerpt=summary[:1500] or None,
        )
    )
    session.flush()
    return signal


def generate_candidate_signals(
    session: Session,
    settings: Settings,
    *,
    max_signals: int = 30,
    shortlist: int = 10,
    now: datetime | None = None,
) -> list[Signal]:
    """Create signals for unlinked documents, best-ranked first.

    Deterministic scoring runs before any paid model call. The shortlist is
    only a prioritisation order, not a claim of importance.
    """
    now = now or datetime.now(UTC)
    stmt = (
        select(Document)
        .outerjoin(SignalDocument, SignalDocument.document_id == Document.id)
        .where(SignalDocument.document_id.is_(None))
        .where(Document.extraction_status.in_(CANDIDATE_STATUSES))
        .order_by(Document.retrieved_at.desc())
        .limit(300)
    )
    documents = list(session.scalars(stmt))
    if not documents:
        return []

    scored: list[tuple[float, Document, Source | None, int]] = []
    hash_counts: dict[str, int] = {}
    for document in documents:
        if document.content_hash not in hash_counts:
            hash_counts[document.content_hash] = duplicate_count_for_hash(
                session, document.content_hash
            )
        duplicate_count = max(0, hash_counts[document.content_hash] - 1)
        source = session.get(Source, document.source_id)
        components, _ = heuristic_scores(document, source, duplicate_count=duplicate_count, now=now)
        from .ranking import compute_total

        scored.append((compute_total(components), document, source, duplicate_count))

    scored.sort(key=lambda row: row[0], reverse=True)
    created: list[Signal] = []
    for index, (_, document, source, duplicate_count) in enumerate(scored[:max_signals]):
        status = SignalStatus.SHORTLISTED.value if index < shortlist else SignalStatus.NEW.value
        signal = create_signal_from_document(
            session,
            document,
            source,
            duplicate_count=duplicate_count,
            status=status,
            now=now,
        )
        if signal is not None:
            created.append(signal)
    logger.info(
        "candidate_signals_generated",
        extra={"documents": len(documents), "signals": len(created), "shortlist": shortlist},
    )
    return created


def get_related_signals(
    session: Session,
    signal: Signal,
    *,
    days: int = 60,
    limit: int = 10,
) -> list[Signal]:
    anchor = signal.first_seen_at or datetime.now(UTC)
    window_start = anchor - timedelta(days=days)
    stmt = (
        select(Signal)
        .where(Signal.id != signal.id)
        .where(Signal.first_seen_at >= window_start)
        .where(Signal.first_seen_at <= anchor + timedelta(days=days))
        .order_by(Signal.total_rank_score.desc())
        .limit(limit)
    )
    if signal.category and signal.category != "other":
        stmt = stmt.where(Signal.category == signal.category)
    related = list(session.scalars(stmt))
    if len(related) < limit:
        extra = session.scalars(
            select(Signal)
            .where(Signal.id != signal.id)
            .where(Signal.first_seen_at >= window_start)
            .where(Signal.id.not_in([item.id for item in related] + [signal.id]))
            .order_by(Signal.total_rank_score.desc())
            .limit(limit - len(related))
        )
        related.extend(extra)
    return related


def signal_documents(session: Session, signal_id) -> list[tuple[SignalDocument, Document, Source]]:
    rows = session.execute(
        select(SignalDocument, Document, Source)
        .join(Document, Document.id == SignalDocument.document_id)
        .join(Source, Source.id == Document.source_id)
        .where(SignalDocument.signal_id == signal_id)
        .order_by(SignalDocument.relationship_type)
    ).all()
    return [(row[0], row[1], row[2]) for row in rows]
