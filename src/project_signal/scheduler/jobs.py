"""Persisted, idempotent jobs.

A database lease (``job_locks``) prevents overlapping runs across processes
and restarts. ``job_runs`` records idempotency keys so a completed daily job is
not repeated. Transient failures can be retried with exponential backoff.
"""

from __future__ import annotations

import asyncio
import os
import random
import socket
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..ai.budget import AIBudgetError
from ..ai.client import OpenRouterClient
from ..ai.stages import (
    collect_documents,
    discover_connections,
    draft_editorial,
    run_research_pipeline,
)
from ..collectors.ingest import run_collection
from ..collectors.registry import SourceRegistry
from ..config import Settings
from ..db import Database
from ..discovery.signals import generate_candidate_signals, get_related_signals
from ..enums import JobStatus, PredictionStatus, SignalStatus
from ..logging import get_logger
from ..models import (
    Hypothesis,
    JobLock,
    JobRun,
    PostCandidate,
    Prediction,
    ResearchReport,
    Signal,
    utcnow,
)

logger = get_logger(__name__)


class JobRetryableError(RuntimeError):
    pass


class JobRunner:
    def __init__(self, db: Database, settings: Settings, *, sleeper=time.sleep) -> None:
        self._db = db
        self._settings = settings
        self._sleep = sleeper

    def run(
        self,
        name: str,
        idempotency_key: str,
        func: Callable[[Session], dict[str, Any] | None],
        *,
        lease_seconds: int = 7200,
        retries: int = 2,
    ) -> dict[str, Any]:
        owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        for attempt in range(retries + 1):
            try:
                return self._run_once(
                    name, idempotency_key, func, owner=owner, lease_seconds=lease_seconds
                )
            except JobRetryableError as exc:
                if attempt < retries:
                    delay = min(30.0, (2**attempt) + random.uniform(0.0, 0.5))
                    logger.warning(
                        "job_retrying",
                        extra={
                            "job": name,
                            "attempt": attempt + 1,
                            "delay": delay,
                            "error": str(exc),
                        },
                    )
                    self._sleep(delay)
                    continue
                logger.error("job_retry_exhausted", extra={"job": name, "error": str(exc)})
                self._record_failure(name, idempotency_key, exc)
                raise
            except Exception as exc:
                self._record_failure(name, idempotency_key, exc)
                raise
        return {"status": "failed"}

    def _record_failure(self, name: str, idempotency_key: str, exc: Exception) -> None:
        try:
            with self._db.session() as session:
                run = session.scalar(
                    select(JobRun).where(
                        JobRun.job_name == name,
                        JobRun.idempotency_key == idempotency_key,
                    )
                )
                if run is None:
                    run = JobRun(
                        job_name=name,
                        idempotency_key=idempotency_key,
                        status=JobStatus.FAILED.value,
                        started_at=utcnow(),
                        attempts=1,
                        metadata_json={},
                    )
                    session.add(run)
                run.status = JobStatus.FAILED.value
                run.finished_at = utcnow()
                run.error_summary = str(exc)[:1000]
                run.attempts = max(1, run.attempts)
        except Exception:
            logger.exception("job_failure_record_failed", extra={"job": name})

    def _run_once(
        self,
        name: str,
        idempotency_key: str,
        func: Callable[[Session], dict[str, Any] | None],
        *,
        owner: str,
        lease_seconds: int,
    ) -> dict[str, Any]:
        with self._db.session() as lock_session:
            if not self._acquire_lock(lock_session, name, owner, lease_seconds):
                logger.info("job_locked", extra={"job": name, "owner": owner})
                return {"status": "skipped", "reason": "another run holds the lock"}
        try:
            with self._db.session() as session:
                existing = session.scalar(
                    select(JobRun).where(
                        JobRun.job_name == name,
                        JobRun.idempotency_key == idempotency_key,
                    )
                )
                if existing is not None and existing.status == JobStatus.SUCCEEDED.value:
                    return {"status": "skipped", "reason": "already completed"}
                if existing is None:
                    run = JobRun(
                        job_name=name,
                        idempotency_key=idempotency_key,
                        status=JobStatus.RUNNING.value,
                        metadata_json={},
                    )
                    session.add(run)
                else:
                    run = existing
                    run.status = JobStatus.RUNNING.value
                    run.attempts += 1
                    run.started_at = utcnow()
                    run.finished_at = None
                    run.error_summary = None
                session.flush()
                result = func(session) or {}
                run.status = JobStatus.SUCCEEDED.value
                run.finished_at = utcnow()
                run.metadata_json = result if isinstance(result, dict) else {"result": result}
                return {"status": "succeeded", **run.metadata_json}
        finally:
            with self._db.session() as lock_session:
                self._release_lock(lock_session, name, owner)

    @staticmethod
    def _acquire_lock(session: Session, name: str, owner: str, lease_seconds: int) -> bool:
        now = utcnow()
        expires = now + timedelta(seconds=lease_seconds)
        try:
            with session.begin_nested():
                session.add(JobLock(name=name, owner=owner, acquired_at=now, expires_at=expires))
                session.flush()
            return True
        except IntegrityError:
            result = session.execute(
                update(JobLock)
                .where(JobLock.name == name, JobLock.expires_at < now)
                .values(owner=owner, acquired_at=now, expires_at=expires)
            )
            return bool(getattr(result, "rowcount", 0))

    @staticmethod
    def _release_lock(session: Session, name: str, owner: str) -> None:
        session.execute(delete(JobLock).where(JobLock.name == name, JobLock.owner == owner))


def job_collect(session: Session, settings: Settings, registry: SourceRegistry) -> dict[str, Any]:
    stats = run_collection(session, settings, registry)
    return stats.as_dict()


def job_rank(session: Session, settings: Settings) -> dict[str, Any]:
    signals = generate_candidate_signals(session, settings)
    return {
        "signals": len(signals),
        "shortlisted": sum(
            1 for signal in signals if signal.status == SignalStatus.SHORTLISTED.value
        ),
    }


def job_research(
    session: Session,
    settings: Settings,
    *,
    limit: int = 3,
    signal_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    stmt = select(Signal)
    if signal_ids:
        stmt = stmt.where(Signal.id.in_(signal_ids))
    else:
        stmt = stmt.where(Signal.status == SignalStatus.SHORTLISTED.value)
    signals = list(session.scalars(stmt.order_by(Signal.total_rank_score.desc()).limit(limit)))
    ai = OpenRouterClient(settings, session)
    results: list[dict[str, Any]] = []
    try:
        for signal in signals:
            signal_id = str(signal.id)
            try:
                report = run_research_pipeline(session, settings, signal, client=ai)
                results.append(
                    {
                        "signal_id": signal_id,
                        "report_id": str(report.id) if report else None,
                        "status": report.status if report else "skipped",
                    }
                )
            except AIBudgetError as exc:
                results.append({"signal_id": signal_id, "stopped": str(exc)})
                break
            except Exception as exc:  # keep processing other candidates
                session.rollback()
                logger.exception("research_failed", extra={"signal_id": signal_id})
                results.append({"signal_id": signal_id, "error": str(exc)[:300]})
    finally:
        ai.close()
    return {"candidates": len(signals), "results": results}


def job_connections(session: Session, settings: Settings, *, limit: int = 20) -> dict[str, Any]:
    signals = list(
        session.scalars(
            select(Signal)
            .where(
                Signal.status.in_([SignalStatus.SHORTLISTED.value, SignalStatus.RESEARCHED.value])
            )
            .order_by(Signal.total_rank_score.desc())
            .limit(limit)
        )
    )
    ai = OpenRouterClient(settings, session)
    created_total = 0
    try:
        for signal in signals:
            related = get_related_signals(session, signal)
            if not related:
                continue
            meta: list[dict[str, Any]] = []
            try:
                created = discover_connections(session, settings, ai, signal, related, meta)
                created_total += len(created)
            except AIBudgetError as exc:
                logger.warning("connections_budget_stop", extra={"error": str(exc)})
                break
    finally:
        ai.close()
    return {"signals": len(signals), "connections_created": created_total}


def job_editorial(session: Session, settings: Settings, *, limit: int = 5) -> dict[str, Any]:
    reports = list(
        session.scalars(
            select(ResearchReport)
            .where(ResearchReport.status == "draft")
            .order_by(ResearchReport.created_at.desc())
            .limit(limit)
        )
    )
    ai = OpenRouterClient(settings, session)
    created_total = 0
    try:
        for report in reports:
            if session.scalar(select(PostCandidate).where(PostCandidate.report_id == report.id)):
                continue
            signal = session.get(Signal, report.signal_id) if report.signal_id else None
            if signal is None:
                continue
            hypotheses = list(
                session.scalars(select(Hypothesis).where(Hypothesis.report_id == report.id))
            )
            related = get_related_signals(session, signal)
            docs = collect_documents(session, signal, related)
            meta: list[dict[str, Any]] = []
            try:
                created = draft_editorial(
                    session, settings, ai, signal, report, hypotheses, docs, meta
                )
                created_total += len(created)
            except AIBudgetError as exc:
                logger.warning("editorial_budget_stop", extra={"error": str(exc)})
                break
    finally:
        ai.close()
    return {"reports": len(reports), "drafts_created": created_total}


def job_briefing(session: Session, settings: Settings) -> dict[str, Any]:
    from ..telegram.briefing import build_briefing, send_briefing

    text = build_briefing(session, settings)
    sent = False
    if settings.telegram_bot_token and settings.allowed_telegram_user_ids:
        candidates = list(
            session.scalars(
                select(Signal)
                .where(Signal.status == SignalStatus.SHORTLISTED.value)
                .order_by(Signal.total_rank_score.desc())
                .limit(5)
            )
        )
        asyncio.run(
            send_briefing(
                settings,
                text,
                [(str(signal.id), signal.title) for signal in candidates],
            )
        )
        sent = True
    return {"characters": len(text), "sent": sent}


def due_predictions(session: Session, now: datetime | None = None) -> list[Prediction]:
    now = now or datetime.now(UTC)
    return list(
        session.scalars(
            select(Prediction)
            .where(Prediction.status == PredictionStatus.OPEN.value)
            .where(Prediction.review_date <= now)
            .order_by(Prediction.review_date)
        )
    )


def job_weekly(session: Session, settings: Settings) -> dict[str, Any]:
    due = due_predictions(session)
    top = session.scalar(
        select(Signal)
        .where(Signal.status == SignalStatus.SHORTLISTED.value)
        .order_by(Signal.total_rank_score.desc())
        .limit(1)
    )
    report_id = None
    if top is not None:
        ai = OpenRouterClient(settings, session)
        try:
            report = run_research_pipeline(session, settings, top, client=ai)
            report_id = str(report.id) if report else None
        finally:
            ai.close()
    return {
        "predictions_due": [
            {
                "id": str(item.id),
                "prediction": item.prediction,
                "review_date": item.review_date.isoformat() if item.review_date else None,
            }
            for item in due
        ],
        "research_report_id": report_id,
    }


def job_retention(session: Session, settings: Settings) -> dict[str, Any]:
    cutoff = datetime.now(UTC) - timedelta(days=settings.extracted_text_retention_days)
    from ..models import Document

    documents = list(
        session.scalars(
            select(Document)
            .where(Document.retrieved_at < cutoff)
            .where(Document.extracted_text.is_not(None))
            .limit(500)
        )
    )
    for document in documents:
        document.extracted_text = None
        document.metadata_json = {
            **(document.metadata_json or {}),
            "text_pruned_at": utcnow().isoformat(),
            "text_pruned_reason": "retention policy",
        }
    return {"documents_pruned": len(documents)}
