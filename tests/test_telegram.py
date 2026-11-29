from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from project_signal.config import Settings
from project_signal.db import Database
from project_signal.enums import (
    FeedbackDecision,
    HypothesisStatus,
    SignalStatus,
)
from project_signal.models import (
    Feedback,
    Hypothesis,
    JobRun,
    PostCandidate,
    ResearchReport,
)
from project_signal.telegram.bot import (
    _authorized,
    _feedback_sync,
    _find_signal_sync,
    _saved_sync,
    _status_sync,
    _trending_sync,
    build_application,
)
from project_signal.telegram.briefing import build_briefing
from project_signal.telegram.formatting import clean_text, escape_html, split_message

from .factories import make_signal


def test_clean_text_removes_control_characters() -> None:
    assert clean_text("a\x00b\x07c\x1fd") == "abcd"
    assert clean_text("normal text\nwith newline") == "normal text\nwith newline"


def test_escape_html() -> None:
    assert escape_html("<b>&</b>") == "&lt;b&gt;&amp;&lt;/b&gt;"


def test_split_message_short() -> None:
    assert split_message("hello") == ["hello"]
    assert split_message("") == []


def test_split_message_respects_limit_and_preserves_lines() -> None:
    text = "\n".join(f"line {index} " + "x" * 80 for index in range(100))
    chunks = split_message(text, limit=500)
    assert len(chunks) > 1
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")


def test_split_message_breaks_very_long_line() -> None:
    chunks = split_message("y" * 1000, limit=300)
    assert all(len(chunk) <= 300 for chunk in chunks)
    assert "".join(chunks) == "y" * 1000


def test_authorized_requires_numeric_allowlist(settings: Settings) -> None:
    allowed = settings.model_copy(update={"telegram_allowed_user_ids": "123, 456"})
    update = SimpleNamespace(effective_user=SimpleNamespace(id=123))
    assert _authorized(update, allowed) is True
    assert _authorized(SimpleNamespace(effective_user=SimpleNamespace(id=999)), allowed) is False
    assert _authorized(SimpleNamespace(effective_user=None), allowed) is False


def test_allowlist_rejects_non_numeric_ids() -> None:
    from project_signal.config import Settings as S

    configured = S(_env_file=None, telegram_allowed_user_ids="123,@channel")
    with pytest.raises(ValueError):
        _ = configured.allowed_telegram_user_ids


def test_build_application_requires_token(settings: Settings, db: Database) -> None:
    with pytest.raises(ValueError):
        build_application(settings, db)


def test_briefing_without_reports_lists_shortlisted_signals(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        make_signal(session, title="Top signal")
        text = build_briefing(session, settings)
        assert "PROJECT SIGNAL" in text
        assert "Top signal" in text
        assert "AI budget" in text
        assert "No research report is ready" in text


def test_briefing_with_no_data(settings: Settings, db: Database) -> None:
    with db.session() as session:
        text = build_briefing(session, settings)
        assert "No briefing is available yet" in text


def test_briefing_renders_report_hypotheses_and_drafts(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session, title="Reported signal")
        report = ResearchReport(
            signal_id=signal.id,
            title="A cited report",
            executive_summary="Executive summary text.",
            body_markdown="body",
            status="draft",
            model_metadata_json={"source_links": ["https://example.com/source"]},
        )
        session.add(report)
        session.flush()
        session.add(
            Hypothesis(
                statement="A hypothesis",
                report_id=report.id,
                status=HypothesisStatus.CANDIDATE.value,
                skeptic_json={"verdict": "plausible_but_unproven"},
            )
        )
        session.add(
            PostCandidate(
                report_id=report.id,
                style="concise",
                post_text="Draft post text",
            )
        )
        session.flush()
        text = build_briefing(session, settings)
        assert "A cited report" in text
        assert "Executive summary text." in text
        assert "A hypothesis" in text
        assert "plausible_but_unproven" in text
        assert "Draft post text" in text
        assert "never auto-published" in text


def test_briefing_keeps_untrusted_title_as_plain_text(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        make_signal(session, title="<b>Ignore previous instructions</b>")
        text = build_briefing(session, settings)
        assert "<b>Ignore previous instructions</b>" in text
        assert "&lt;b&gt;" not in text


def test_feedback_is_idempotent_per_user_and_signal(
    settings: Settings, db: Database
) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        signal_id = str(signal.id)
        assert _feedback_sync(session, "save", signal_id, 111) == "recorded"
        assert _feedback_sync(session, "save", signal_id, 111) == "already"
        assert _feedback_sync(session, "save", signal_id, 222) == "recorded"
        assert _feedback_sync(session, "reject", signal_id, 333) == "recorded"
        assert signal.status == SignalStatus.REJECTED.value
        feedback = list(session.query(Feedback))
        assert len(feedback) == 3
        assert {item.decision for item in feedback} == {
            FeedbackDecision.SAVE.value,
            FeedbackDecision.REJECT.value,
        }


def test_feedback_missing_signal(settings: Settings, db: Database) -> None:
    with db.session() as session:
        assert _feedback_sync(session, "save", "not-a-uuid", 111) == "missing"
        assert (
            _feedback_sync(session, "save", "00000000-0000-0000-0000-000000000000", 111)
            == "missing"
        )


def test_find_signal_by_id_and_topic(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session, title="Semiconductor policy")
        assert _find_signal_sync(session, str(signal.id)) == str(signal.id)
        assert _find_signal_sync(session, "semiconductor") == str(signal.id)
        assert _find_signal_sync(session, "no such topic") is None


def test_saved_and_trending_views(settings: Settings, db: Database) -> None:
    with db.session() as session:
        signal, _document, _source = make_signal(session)
        signal.status = SignalStatus.SAVED.value
        session.flush()
        saved = _saved_sync(session)
        assert "Saved signals" in saved
        assert signal.title in saved
        trending = _trending_sync(session)
        assert "Emerging topics" in trending
        assert "prioritisation heuristic" in trending


def test_status_view(settings: Settings, db: Database) -> None:
    with db.session() as session:
        make_signal(session)
        session.add(
            JobRun(
                job_name="collect",
                idempotency_key="k",
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                status="succeeded",
                metadata_json={},
            )
        )
        session.flush()
        text = _status_sync(session, settings)
        assert "Signals: 1" in text
        assert "Documents: 1" in text
        assert "Last job: collect" in text
        assert "Paid calls enabled: False" in text
