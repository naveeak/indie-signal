from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from project_signal.config import Settings
from project_signal.db import Database
from project_signal.enums import HypothesisStatus, JobStatus, PredictionStatus
from project_signal.models import Hypothesis, JobLock, JobRun, Prediction, utcnow
from project_signal.scheduler.jobs import (
    JobRetryableError,
    JobRunner,
    due_predictions,
    job_retention,
)

from .factories import days_ago, make_signal


def test_successful_job_records_run_and_releases_lock(
    settings: Settings, db: Database
) -> None:
    runner = JobRunner(db, settings)
    result = runner.run("rank", "2024-01-01", lambda session: {"signals": 3})
    assert result == {"status": "succeeded", "signals": 3}
    with db.session() as session:
        run = session.scalar(select(JobRun))
        assert run is not None
        assert run.status == JobStatus.SUCCEEDED.value
        assert run.metadata_json == {"signals": 3}
        assert session.scalar(select(JobLock)) is None


def test_completed_job_is_idempotent(settings: Settings, db: Database) -> None:
    calls = []

    def work(session) -> dict[str, int]:
        calls.append(1)
        return {"n": 1}

    runner = JobRunner(db, settings)
    assert runner.run("rank", "same-key", work)["status"] == "succeeded"
    second = runner.run("rank", "same-key", work)
    assert second["status"] == "skipped"
    assert len(calls) == 1
    with db.session() as session:
        assert len(list(session.scalars(select(JobRun)))) == 1


def test_active_lease_skips_overlapping_run(settings: Settings, db: Database) -> None:
    with db.session() as session:
        session.add(
            JobLock(
                name="collect",
                owner="another-process",
                acquired_at=utcnow(),
                expires_at=utcnow() + timedelta(minutes=10),
            )
        )
    result = JobRunner(db, settings).run("collect", "key", lambda session: {"ran": True})
    assert result["status"] == "skipped"
    assert "lock" in result["reason"]
    with db.session() as session:
        assert session.scalar(select(JobRun)) is None


def test_expired_lease_can_be_taken_over(settings: Settings, db: Database) -> None:
    with db.session() as session:
        session.add(
            JobLock(
                name="collect",
                owner="dead-process",
                acquired_at=days_ago(1),
                expires_at=days_ago(0.5),
            )
        )
    result = JobRunner(db, settings).run("collect", "key", lambda session: {"ran": True})
    assert result["status"] == "succeeded"


def test_retryable_error_is_retried_with_backoff(settings: Settings, db: Database) -> None:
    attempts = []
    delays: list[float] = []

    def work(session) -> dict[str, int]:
        attempts.append(1)
        if len(attempts) == 1:
            raise JobRetryableError("temporary")
        return {"attempt": len(attempts)}

    runner = JobRunner(db, settings, sleeper=delays.append)
    result = runner.run("collect", "key", work, retries=1)
    assert result["status"] == "succeeded"
    assert result["attempt"] == 2
    assert delays and delays[0] > 0


def test_non_retryable_error_is_recorded_and_reraised(
    settings: Settings, db: Database
) -> None:
    def work(session) -> dict[str, int]:
        raise ValueError("bad data")

    with pytest.raises(ValueError):
        JobRunner(db, settings).run("collect", "key", work, retries=2)
    with db.session() as session:
        run = session.scalar(select(JobRun))
        assert run is not None
        assert run.status == JobStatus.FAILED.value
        assert "bad data" in str(run.error_summary)


def test_failed_job_can_be_rerun_with_same_key(settings: Settings, db: Database) -> None:
    def fail(session) -> dict[str, int]:
        raise ValueError("first attempt failed")

    runner = JobRunner(db, settings)
    with pytest.raises(ValueError):
        runner.run("collect", "key", fail, retries=0)
    result = runner.run("collect", "key", lambda session: {"ok": True})
    assert result["status"] == "succeeded"
    with db.session() as session:
        run = session.scalar(select(JobRun))
        assert run is not None
        assert run.status == JobStatus.SUCCEEDED.value
        assert run.attempts == 2


def test_due_predictions_returns_only_open_past_reviews(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        hypothesis = Hypothesis(
            statement="H",
            status=HypothesisStatus.SUPPORTED.value,
        )
        session.add(hypothesis)
        session.flush()
        session.add(
            Prediction(
                hypothesis_id=hypothesis.id,
                prediction="due",
                review_date=days_ago(1),
                status=PredictionStatus.OPEN.value,
            )
        )
        session.add(
            Prediction(
                hypothesis_id=hypothesis.id,
                prediction="future",
                review_date=utcnow() + timedelta(days=5),
                status=PredictionStatus.OPEN.value,
            )
        )
        session.add(
            Prediction(
                hypothesis_id=hypothesis.id,
                prediction="confirmed",
                review_date=days_ago(1),
                status=PredictionStatus.CONFIRMED.value,
            )
        )
        session.flush()
        due = due_predictions(session)
        assert [item.prediction for item in due] == ["due"]
        assert signal.id is not None


def test_retention_prunes_old_extracted_text(settings: Settings, db: Database) -> None:
    with db.session() as session:
        _signal, old_document, _source = make_signal(session)
        old_document.retrieved_at = days_ago(settings.extracted_text_retention_days + 1)
        _signal2, fresh_document, _source2 = make_signal(session, title="Fresh")
        session.flush()
        old_id, fresh_id = old_document.id, fresh_document.id
    with db.session() as session:
        result = job_retention(session, settings)
        assert result == {"documents_pruned": 1}
    with db.session() as session:
        from project_signal.models import Document

        assert session.get(Document, old_id).extracted_text is None
        assert session.get(Document, fresh_id).extracted_text is not None
