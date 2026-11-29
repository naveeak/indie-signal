"""SQLAlchemy 2.x models matching ``docs/DATA_MODEL.md``.

Generic SQLAlchemy types are used so the test suite can run on SQLite while
production runs on PostgreSQL. JSON columns become ``JSONB`` on PostgreSQL.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .enums import (
    ConfidenceLabel,
    ConnectionStatus,
    CostConfidence,
    EditorialStatus,
    EvidenceRelationship,
    ExtractionStatus,
    HypothesisStatus,
    JobStatus,
    PredictionStatus,
    SignalStatus,
    SourceType,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


JSONType = JSON().with_variant(JSONB(), "postgresql")

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    publisher: Mapped[str | None] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=SourceType.NEWS.value, index=True
    )
    reliability_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    documents: Mapped[list[Document]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("source_id", "content_hash", name="uq_documents_source_hash"),
        Index("ix_documents_published_at", "published_at"),
        Index("ix_documents_retrieved_at", "retrieved_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(String(255))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    extracted_text: Mapped[str | None] = mapped_column(Text)
    extraction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ExtractionStatus.PENDING.value, index=True
    )
    language: Mapped[str | None] = mapped_column(String(16))
    http_status: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    source: Mapped[Source] = relationship(back_populates="documents")
    signal_links: Mapped[list[SignalDocument]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Entity(Base):
    __tablename__ = "entities"
    __table_args__ = (
        UniqueConstraint("canonical_name", "entity_type", name="uq_entities_name_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    canonical_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    country_code: Mapped[str | None] = mapped_column(String(2))
    aliases_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)

    signal_links: Mapped[list[SignalEntity]] = relationship(
        back_populates="entity", cascade="all, delete-orphan"
    )


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = (
        Index("ix_signals_first_seen_at", "first_seen_at"),
        Index("ix_signals_total_rank_score", "total_rank_score"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="other", index=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    event_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    significance_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    novelty_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    evidence_quality_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    strategic_relevance_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    connection_potential_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    underreported_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_rank_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=SignalStatus.NEW.value, index=True
    )
    assessment_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    document_links: Mapped[list[SignalDocument]] = relationship(
        back_populates="signal", cascade="all, delete-orphan"
    )
    entity_links: Mapped[list[SignalEntity]] = relationship(
        back_populates="signal", cascade="all, delete-orphan"
    )


class SignalDocument(Base):
    __tablename__ = "signal_documents"

    signal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signals.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    relationship_type: Mapped[str] = mapped_column(
        "relationship",
        String(32),
        primary_key=True,
        default=EvidenceRelationship.PRIMARY.value,
    )
    passage_or_excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    signal: Mapped[Signal] = relationship(back_populates="document_links")
    document: Mapped[Document] = relationship(back_populates="signal_links")


class SignalEntity(Base):
    __tablename__ = "signal_entities"

    signal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signals.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True
    )
    relationship_description: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)

    signal: Mapped[Signal] = relationship(back_populates="entity_links")
    entity: Mapped[Entity] = relationship(back_populates="signal_links")


class Connection(Base):
    __tablename__ = "connections"
    __table_args__ = (
        CheckConstraint("signal_a_id <> signal_b_id", name="distinct_signals"),
        UniqueConstraint("signal_a_id", "signal_b_id", name="uq_connections_pair"),
        Index("ix_connections_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    signal_a_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signals.id", ondelete="CASCADE"), nullable=False, index=True
    )
    signal_b_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signals.id", ondelete="CASCADE"), nullable=False, index=True
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    confidence_label: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ConfidenceLabel.LOW.value
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ConnectionStatus.CANDIDATE.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ResearchReport(Base):
    __tablename__ = "research_reports"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("signals.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    executive_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    model_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )

    hypotheses: Mapped[list[Hypothesis]] = relationship(back_populates="report")
    post_candidates: Mapped[list[PostCandidate]] = relationship(back_populates="report")


class Hypothesis(Base):
    __tablename__ = "hypotheses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_reports.id", ondelete="CASCADE"), index=True
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    supporting_evidence_json: Mapped[list[Any]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    contradictory_evidence_json: Mapped[list[Any]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    assumptions_json: Mapped[list[Any]] = mapped_column(JSONType, nullable=False, default=list)
    alternative_explanations_json: Mapped[list[Any]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    missing_information_json: Mapped[list[Any]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    falsification_test: Mapped[str] = mapped_column(Text, nullable=False, default="")
    confidence_label: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ConfidenceLabel.LOW.value
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=HypothesisStatus.CANDIDATE.value, index=True
    )
    skeptic_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    report: Mapped[ResearchReport | None] = relationship(back_populates="hypotheses")
    predictions: Mapped[list[Prediction]] = relationship(
        back_populates="hypothesis", cascade="all, delete-orphan"
    )


class Prediction(Base):
    __tablename__ = "predictions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    hypothesis_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("hypotheses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    prediction: Mapped[str] = mapped_column(Text, nullable=False)
    measurable_outcome: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope: Mapped[str] = mapped_column(Text, nullable=False, default="")
    causal_mechanism: Mapped[str] = mapped_column(Text, nullable=False, default="")
    time_horizon: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    review_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    assumptions_json: Mapped[list[Any]] = mapped_column(JSONType, nullable=False, default=list)
    disconfirming_json: Mapped[list[Any]] = mapped_column(JSONType, nullable=False, default=list)
    confidence_label: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ConfidenceLabel.LOW.value
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=PredictionStatus.OPEN.value, index=True
    )
    review_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    hypothesis: Mapped[Hypothesis] = relationship(back_populates="predictions")


class PostCandidate(Base):
    __tablename__ = "post_candidates"
    __table_args__ = (
        UniqueConstraint("report_id", "style", name="uq_post_candidates_report_style"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    style: Mapped[str] = mapped_column(String(32), nullable=False)
    post_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_links_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    editorial_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=EditorialStatus.DRAFT.value, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    report: Mapped[ResearchReport] = relationship(back_populates="post_candidates")


class Feedback(Base):
    __tablename__ = "feedback"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    post_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("post_candidates.id", ondelete="SET NULL"), index=True
    )
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("signals.id", ondelete="SET NULL"), index=True
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    rating: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str | None] = mapped_column(Text)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )


class ModelUsage(Base):
    __tablename__ = "model_usage"
    __table_args__ = (
        Index("ix_model_usage_created_at", "created_at"),
        Index("ix_model_usage_cost_confidence", "cost_confidence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="openrouter")
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(255))
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reported_cost_usd: Mapped[float | None] = mapped_column(Float)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float)
    cost_confidence: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CostConfidence.UNKNOWN.value
    )
    purpose: Mapped[str | None] = mapped_column(String(64), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (
        UniqueConstraint("job_name", "idempotency_key", name="uq_job_runs_name_key"),
        Index("ix_job_runs_started_at", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=JobStatus.RUNNING.value, index=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_summary: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)


class JobLock(Base):
    """Lease row preventing overlapping runs across processes/restarts."""

    __tablename__ = "job_locks"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
