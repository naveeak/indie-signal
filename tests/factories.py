"""Small object factories shared by tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from project_signal.enums import ExtractionStatus, SignalStatus, SourceType
from project_signal.models import Document, Signal, SignalDocument, Source


def make_signal(
    session: Session,
    *,
    title: str = "India announces semiconductor policy",
    summary: str = "A summary of the development.",
    category: str = "ai_semiconductors_technology",
    status: str = SignalStatus.SHORTLISTED.value,
    text: str | None = (
        "India announced a new semiconductor policy with production incentives. "
        "The policy includes funding for fabrication and design companies. "
    ),
    source_type: str = SourceType.NEWS.value,
    published_at: datetime | None = None,
    first_seen_at: datetime | None = None,
) -> tuple[Signal, Document, Source]:
    suffix = uuid.uuid4().hex[:10]
    now = datetime.now(UTC)
    source = Source(
        url=f"https://example.com/{suffix}",
        domain="example.com",
        publisher="Example Publisher",
        source_type=source_type,
    )
    session.add(source)
    session.flush()
    document = Document(
        source_id=source.id,
        title=title,
        retrieved_at=now,
        published_at=published_at or now,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        extracted_text=text,
        extraction_status=(
            ExtractionStatus.EXTRACTED.value if text else ExtractionStatus.METADATA_ONLY.value
        ),
        metadata_json={"collector_summary": summary},
    )
    session.add(document)
    session.flush()
    signal = Signal(
        title=title,
        summary=summary,
        category=category,
        first_seen_at=first_seen_at or published_at or now,
        event_date=published_at or now,
        status=status,
        assessment_json={},
    )
    session.add(signal)
    session.flush()
    session.add(
        SignalDocument(
            signal_id=signal.id,
            document_id=document.id,
            relationship_type="primary",
        )
    )
    session.flush()
    return signal, document, source


def days_ago(days: float) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)
