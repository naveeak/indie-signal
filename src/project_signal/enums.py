"""Shared string enums.

Stored as plain strings (not native database enums) so migrations stay simple
and adding a value does not require a type change.
"""

from __future__ import annotations

from enum import StrEnum


class SourceType(StrEnum):
    NEWS = "news"
    OFFICIAL = "official"
    THINK_TANK = "think_tank"
    ACADEMIC = "academic"
    DATASET = "dataset"
    SOCIAL = "social"


class ExtractionStatus(StrEnum):
    PENDING = "pending"
    FETCHED = "fetched"
    EXTRACTED = "extracted"
    METADATA_ONLY = "metadata_only"
    FAILED = "failed"
    SKIPPED = "skipped"


class SignalStatus(StrEnum):
    NEW = "new"
    SHORTLISTED = "shortlisted"
    RESEARCHED = "researched"
    REJECTED = "rejected"
    SAVED = "saved"


class EvidenceRelationship(StrEnum):
    PRIMARY = "primary"
    SUPPORTING = "supporting"
    CONTRADICTING = "contradicting"
    CONTEXT = "context"


class ConfidenceLabel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ConnectionStatus(StrEnum):
    CANDIDATE = "candidate"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class HypothesisStatus(StrEnum):
    CANDIDATE = "candidate"
    SUPPORTED = "supported"
    WEAK = "weak"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"


class PredictionStatus(StrEnum):
    OPEN = "open"
    CONFIRMED = "confirmed"
    PARTLY_CONFIRMED = "partly_confirmed"
    FALSIFIED = "falsified"
    EXPIRED = "expired"


class EditorialStatus(StrEnum):
    DRAFT = "draft"
    SAVED = "saved"
    REJECTED = "rejected"
    APPROVED = "approved"


class FeedbackDecision(StrEnum):
    SAVE = "save"
    REJECT = "reject"
    INVESTIGATE = "investigate"


class CostConfidence(StrEnum):
    REPORTED = "reported"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class JobStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
