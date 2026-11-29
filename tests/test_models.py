from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from project_signal.db import Database
from project_signal.enums import SignalStatus
from project_signal.models import (
    Connection,
    Document,
    JobLock,
    JobRun,
    Signal,
    SignalDocument,
    Source,
    utcnow,
)

from .factories import make_signal


def test_create_all_creates_expected_tables(db: Database) -> None:
    names = set(inspect(db.engine).get_table_names())
    assert {
        "sources",
        "documents",
        "entities",
        "signals",
        "signal_documents",
        "signal_entities",
        "connections",
        "research_reports",
        "hypotheses",
        "predictions",
        "post_candidates",
        "feedback",
        "model_usage",
        "job_runs",
        "job_locks",
    } <= names


def test_signal_document_uses_relationship_column(db: Database) -> None:
    columns = {column.name for column in SignalDocument.__table__.columns}
    assert "relationship" in columns
    assert "relationship_type" not in columns


def test_connection_rejects_self_reference(db: Database) -> None:
    with pytest.raises(IntegrityError):
        with db.session() as session:
            signal, _document, _source = make_signal(session)
            session.add(
                Connection(
                    signal_a_id=signal.id,
                    signal_b_id=signal.id,
                    explanation="self",
                    evidence_summary="none",
                )
            )
            session.flush()


def test_connection_pair_is_unique(db: Database) -> None:
    with pytest.raises(IntegrityError):
        with db.session() as session:
            first, _document, _source = make_signal(session)
            second, _document2, _source2 = make_signal(session, title="Second signal")
            session.add(
                Connection(
                    signal_a_id=first.id,
                    signal_b_id=second.id,
                    explanation="one",
                    evidence_summary="none",
                )
            )
            session.flush()
            session.add(
                Connection(
                    signal_a_id=first.id,
                    signal_b_id=second.id,
                    explanation="duplicate",
                    evidence_summary="none",
                )
            )
            session.flush()


def test_document_hash_is_unique_per_source(db: Database) -> None:
    with pytest.raises(IntegrityError):
        with db.session() as session:
            source = Source(url="https://example.com/x", domain="example.com")
            session.add(source)
            session.flush()
            session.add(
                Document(
                    source_id=source.id,
                    content_hash="a" * 64,
                    retrieved_at=utcnow(),
                    metadata_json={},
                )
            )
            session.flush()
            session.add(
                Document(
                    source_id=source.id,
                    content_hash="a" * 64,
                    retrieved_at=utcnow(),
                    metadata_json={},
                )
            )
            session.flush()


def test_job_run_idempotency_key_is_unique(db: Database) -> None:
    with pytest.raises(IntegrityError):
        with db.session() as session:
            session.add(JobRun(job_name="daily", idempotency_key="2024-01-01", metadata_json={}))
            session.flush()
            session.add(JobRun(job_name="daily", idempotency_key="2024-01-01", metadata_json={}))
            session.flush()


def test_job_lock_name_is_primary_key(db: Database) -> None:
    with pytest.raises(IntegrityError):
        with db.session() as session:
            session.add(
                JobLock(
                    name="collect",
                    owner="a",
                    acquired_at=utcnow(),
                    expires_at=utcnow(),
                )
            )
            session.flush()
            session.add(
                JobLock(
                    name="collect",
                    owner="b",
                    acquired_at=utcnow(),
                    expires_at=utcnow(),
                )
            )
            session.flush()


def test_signal_status_defaults_and_json_round_trip(db: Database) -> None:
    with db.session() as session:
        signal = Signal(title="t", summary="s", category="other", assessment_json={"a": [1, 2]})
        session.add(signal)
        session.flush()
        assert signal.status == SignalStatus.NEW.value
    with db.session() as session:
        stored = session.get(Signal, signal.id)
        assert stored is not None
        assert stored.assessment_json == {"a": [1, 2]}


def test_delete_signal_cascades_document_links(db: Database) -> None:
    with db.session() as session:
        signal, document, _source = make_signal(session)
        signal_id = signal.id
        document_id = document.id
    with db.session() as session:
        signal = session.get(Signal, signal_id)
        session.delete(signal)
    with db.session() as session:
        assert session.get(SignalDocument, (signal_id, document_id, "primary")) is None
        assert session.get(Document, document_id) is not None
