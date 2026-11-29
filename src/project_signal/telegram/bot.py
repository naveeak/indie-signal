"""Private Telegram bot using long polling.

Every command and button is restricted to configured numeric user IDs. Output
is plain text (never untrusted HTML/Markdown), split to Telegram's size limit.
Button actions are idempotent per user and signal.
"""

from __future__ import annotations

import asyncio
import functools
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from ..ai.budget import BudgetManager
from ..ai.client import OpenRouterClient
from ..ai.schemas import ContextReport
from ..ai.stages import (
    collect_documents,
    deterministic_context,
    run_research_pipeline,
    skeptic_review,
)
from ..config import Settings
from ..db import Database
from ..discovery.signals import get_related_signals
from ..enums import FeedbackDecision, SignalStatus
from ..logging import get_logger
from ..models import Connection, Feedback, Hypothesis, JobRun, ResearchReport, Signal
from .briefing import build_briefing
from .formatting import clean_text, split_message

logger = get_logger(__name__)

HELP_TEXT = """Project Signal commands

/briefing — latest daily briefing
/research <topic> — research the best stored signal matching a topic
/connections <signal_id or topic> — inspect related signals
/challenge <hypothesis_id> — run adversarial skeptic review
/saved — saved signals
/trending — emerging topics (with methodology)
/budget — monthly AI spend and hard-stop status
/status — worker, database and last collection status
/help — this message

All commands are restricted to the configured numeric Telegram user IDs.
Drafts are for human review. There is no automatic X publishing."""


def _authorized(update: Update, settings: Settings) -> bool:
    user = update.effective_user
    return bool(user and user.id in settings.allowed_telegram_user_ids)


def _message(update: Update):
    message = update.effective_message
    if message is None:
        raise RuntimeError("update has no effective message")
    return message


def _chat_id(update: Update) -> int:
    chat = update.effective_chat
    if chat is None:
        raise RuntimeError("update has no effective chat")
    return chat.id


def _user_id(update: Update) -> int:
    user = update.effective_user
    if user is None:
        raise RuntimeError("update has no effective user")
    return user.id


def _query_message(query):
    message = query.message
    if message is None:
        raise RuntimeError("callback query has no message")
    return message


def restricted(func):
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        settings: Settings = context.application.bot_data["settings"]
        if not _authorized(update, settings):
            logger.warning("telegram_unauthorized")
            return None
        return await func(update, context)

    return wrapper


async def _db_call(db: Database, func):
    def run():
        with db.session() as session:
            return func(session)

    return await asyncio.to_thread(run)


def _spawn(context: ContextTypes.DEFAULT_TYPE, coro) -> None:
    tasks: set[asyncio.Task] = context.application.bot_data.setdefault("background_tasks", set())
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(tasks.discard)


@restricted
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _message(update).reply_text(HELP_TEXT)


@restricted
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _message(update).reply_text(HELP_TEXT)


@restricted
async def budget_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    status = await _db_call(db, lambda session: BudgetManager(session, settings).status().as_dict())
    lines = [
        "AI budget",
        f"Month start (UTC): {status['month_start']}",
        f"Spent: ${status['spent_usd']:.4f}",
        f"Limit: ${status['monthly_limit_usd']:.2f}",
        f"Stop threshold: ${status['stop_threshold_usd']:.2f}",
        f"Remaining: ${status['remaining_usd']:.4f}",
        f"Unknown-cost calls: {status['unknown_cost_calls']}",
        f"Paid calls enabled: {status['paid_calls_enabled']}",
        f"Dry run: {status['dry_run']}",
        f"Can spend now: {status['can_spend']}",
    ]
    if status.get("warning"):
        lines.append(f"Warning: {status['warning']}")
    await _message(update).reply_text("\n".join(lines))


@restricted
async def briefing_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    text = await _db_call(db, lambda session: build_briefing(session, settings))
    for chunk in split_message(text):
        await _message(update).reply_text(chunk, disable_web_page_preview=True)


@restricted
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    text = await _db_call(db, lambda session: _status_sync(session, settings))
    await _message(update).reply_text(text)


def _status_sync(session, settings: Settings) -> str:
    from ..models import Document

    signals = session.scalar(select(func.count()).select_from(Signal)) or 0
    documents = session.scalar(select(func.count()).select_from(Document)) or 0
    reports = session.scalar(select(func.count()).select_from(ResearchReport)) or 0
    last_job = session.scalar(select(JobRun).order_by(JobRun.started_at.desc()).limit(1))
    budget = BudgetManager(session, settings).status()
    lines = [
        "Status",
        f"Signals: {signals}",
        f"Documents: {documents}",
        f"Research reports: {reports}",
        f"AI spend this month: ${budget.spent_usd:.4f} / ${budget.monthly_limit_usd:.2f}",
        f"Paid calls enabled: {budget.paid_calls_enabled}",
    ]
    if last_job:
        lines.extend(
            [
                f"Last job: {last_job.job_name} ({last_job.status})",
                f"Started: {last_job.started_at.isoformat() if last_job.started_at else 'unknown'}",
                f"Finished: {last_job.finished_at.isoformat() if last_job.finished_at else 'running'}",
            ]
        )
        if last_job.error_summary:
            lines.append(f"Last error: {clean_text(last_job.error_summary)[:400]}")
    else:
        lines.append("No jobs have run yet.")
    return "\n".join(lines)


@restricted
async def saved_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    text = await _db_call(db, _saved_sync)
    await _message(update).reply_text(text)


def _saved_sync(session) -> str:
    signals = list(
        session.scalars(
            select(Signal)
            .where(Signal.status == SignalStatus.SAVED.value)
            .order_by(Signal.updated_at.desc())
            .limit(15)
        )
    )
    if not signals:
        return "No saved signals yet."
    lines = ["Saved signals", ""]
    for signal in signals:
        lines.append(f"- {clean_text(signal.title)[:180]} (id: {signal.id})")
        lines.append(f"  {clean_text(signal.summary)[:240]}")
    return "\n".join(lines)


@restricted
async def trending_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    text = await _db_call(db, _trending_sync)
    await _message(update).reply_text(text)


def _trending_sync(session) -> str:
    since = datetime.now(UTC) - timedelta(days=7)
    rows = session.execute(
        select(
            Signal.category,
            func.count(Signal.id),
            func.avg(Signal.total_rank_score),
        )
        .where(Signal.first_seen_at >= since)
        .group_by(Signal.category)
        .order_by(func.count(Signal.id).desc())
        .limit(12)
    ).all()
    if not rows:
        return "No signals in the last 7 days."
    lines = [
        "Emerging topics — last 7 days",
        "Method: counts of stored signals by deterministic topic classification; "
        "average rank is a prioritisation heuristic, not a truth score.",
        "",
    ]
    for category, count, average in rows:
        lines.append(f"- {category}: {count} signals, avg rank {float(average or 0):.2f}")
    return "\n".join(lines)


@restricted
async def research_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    topic = " ".join(context.args or []).strip()
    if not topic:
        await _message(update).reply_text("Usage: /research <topic>")
        return
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    signal_id = await _db_call(db, lambda session: _find_signal_sync(session, topic))
    if signal_id is None:
        await _message(update).reply_text(
            "No stored signal matches that topic. Collect sources first, then try again."
        )
        return
    await _message(update).reply_text(
        f"Research started for signal {signal_id}. This can take a few minutes."
    )
    _spawn(
        context,
        _research_and_notify(
            context.bot,
            _chat_id(update),
            db,
            settings,
            signal_id,
        ),
    )


def _find_signal_sync(session, topic: str) -> str | None:
    try:
        signal = session.get(Signal, uuid.UUID(topic))
        if signal is not None:
            return str(signal.id)
    except ValueError:
        pass
    signal = session.scalar(
        select(Signal)
        .where(or_(Signal.title.ilike(f"%{topic}%"), Signal.summary.ilike(f"%{topic}%")))
        .order_by(Signal.total_rank_score.desc())
        .limit(1)
    )
    return str(signal.id) if signal else None


async def _research_and_notify(
    bot, chat_id: int, db: Database, settings: Settings, signal_id: str
) -> None:
    try:
        result = await asyncio.to_thread(_run_research_sync, db, settings, signal_id)
    except Exception:
        logger.exception("telegram_research_failed", extra={"signal_id": signal_id})
        await bot.send_message(chat_id, "Research failed. Check worker logs.")
        return
    if result is None:
        await bot.send_message(chat_id, "Signal not found.")
        return
    await bot.send_message(
        chat_id,
        "\n".join(
            [
                f"Research finished: {clean_text(result['title'])[:180]}",
                f"Status: {result['status']}",
                f"Report id: {result['report_id']}",
                "",
                clean_text(result["summary"])[:1500],
                "",
                "Use /connections to inspect related signals.",
            ]
        ),
        disable_web_page_preview=True,
    )


def _run_research_sync(db: Database, settings: Settings, signal_id: str) -> dict | None:
    with db.session() as session:
        signal = session.get(Signal, uuid.UUID(signal_id))
        if signal is None:
            return None
        report = run_research_pipeline(session, settings, signal)
        if report is None:
            return {"title": signal.title, "status": "skipped", "report_id": "-", "summary": ""}
        return {
            "title": report.title,
            "status": report.status,
            "report_id": str(report.id),
            "summary": report.executive_summary,
        }


@restricted
async def connections_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args or []).strip()
    if not query:
        await _message(update).reply_text("Usage: /connections <signal_id or topic>")
        return
    db: Database = context.application.bot_data["db"]
    text = await _db_call(db, lambda session: _connections_sync(session, query))
    for chunk in split_message(text):
        await _message(update).reply_text(chunk, disable_web_page_preview=True)


def _connections_sync(session, query: str) -> str:
    signal_id = _find_signal_sync(session, query)
    if signal_id is None:
        return "No matching signal found."
    signal = session.get(Signal, uuid.UUID(signal_id))
    if signal is None:
        return "No matching signal found."
    connections = list(
        session.scalars(
            select(Connection)
            .where(
                or_(
                    Connection.signal_a_id == signal.id,
                    Connection.signal_b_id == signal.id,
                )
            )
            .order_by(Connection.created_at.desc())
            .limit(10)
        )
    )
    lines = [f"Connections for: {clean_text(signal.title)[:180]}", ""]
    if connections:
        for item in connections:
            other_id = item.signal_b_id if item.signal_a_id == signal.id else item.signal_a_id
            other = session.get(Signal, other_id)
            lines.append(
                f"- [{item.confidence_label}/{item.status}] {clean_text(other.title if other else other_id)[:180]}"
            )
            lines.append(f"  {clean_text(item.explanation)[:400]}")
            lines.append(f"  Evidence: {clean_text(item.evidence_summary)[:400]}")
    else:
        lines.append("No evidence-backed connections stored.")
    related = get_related_signals(session, signal, limit=5)
    if related:
        lines.extend(["", "Related signals (category/recency, not proof of coordination):"])
        for item in related:
            lines.append(f"- {clean_text(item.title)[:180]} (id: {item.id})")
    return "\n".join(lines)


@restricted
async def challenge_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    hypothesis_id = " ".join(context.args or []).strip()
    try:
        uuid.UUID(hypothesis_id)
    except ValueError:
        await _message(update).reply_text("Usage: /challenge <hypothesis_id>")
        return
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    await _message(update).reply_text("Skeptic review started.")
    _spawn(
        context,
        _challenge_and_notify(
            context.bot,
            _chat_id(update),
            db,
            settings,
            hypothesis_id,
        ),
    )


async def _challenge_and_notify(
    bot, chat_id: int, db: Database, settings: Settings, hypothesis_id: str
) -> None:
    try:
        result = await asyncio.to_thread(_challenge_sync, db, settings, hypothesis_id)
    except Exception:
        logger.exception("telegram_challenge_failed", extra={"hypothesis_id": hypothesis_id})
        await bot.send_message(chat_id, "Skeptic review failed. Check worker logs.")
        return
    if result is None:
        await bot.send_message(chat_id, "Hypothesis not found.")
        return
    lines = [
        f"Skeptic verdict: {result['verdict']}",
        f"Hypothesis status: {result['status']}",
        f"Statement: {clean_text(result['statement'])[:600]}",
    ]
    if result.get("counterargument"):
        lines.append(f"Strongest counterargument: {clean_text(result['counterargument'])[:800]}")
    if result.get("problems"):
        lines.append(
            "Problems: " + "; ".join(clean_text(item)[:200] for item in result["problems"][:5])
        )
    await bot.send_message(chat_id, "\n".join(lines))


def _challenge_sync(db: Database, settings: Settings, hypothesis_id: str) -> dict | None:
    with db.session() as session:
        hypothesis = session.get(Hypothesis, uuid.UUID(hypothesis_id))
        if hypothesis is None:
            return None
        report = session.get(ResearchReport, hypothesis.report_id) if hypothesis.report_id else None
        signal = session.get(Signal, report.signal_id) if report and report.signal_id else None
        if signal is None:
            return {
                "verdict": "insufficient_evidence",
                "status": hypothesis.status,
                "statement": hypothesis.statement,
                "counterargument": "No linked signal was found.",
                "problems": [],
            }
        context_data = (signal.assessment_json or {}).get("context")
        context = (
            ContextReport.model_validate(context_data)
            if context_data
            else deterministic_context(signal, collect_documents(session, signal, []))
        )
        ai = OpenRouterClient(settings, session)
        try:
            review = skeptic_review(session, settings, ai, signal, context, hypothesis, [])
        finally:
            ai.close()
        if review is None:
            return {
                "verdict": "not run (AI disabled or provider error)",
                "status": hypothesis.status,
                "statement": hypothesis.statement,
                "counterargument": "",
                "problems": [],
            }
        return {
            "verdict": review.verdict,
            "status": hypothesis.status,
            "statement": hypothesis.statement,
            "counterargument": review.strongest_counterargument,
            "problems": review.problems,
        }


@restricted
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    data = query.data or ""
    action, _, signal_id = data.partition(":")
    if action not in {"save", "reject", "investigate"}:
        return
    db: Database = context.application.bot_data["db"]
    settings: Settings = context.application.bot_data["settings"]
    result = await _db_call(
        db,
        lambda session: _feedback_sync(session, action, signal_id, _user_id(update)),
    )
    if result == "missing":
        await _query_message(query).reply_text("Signal not found.")
        return
    if result == "already":
        await _query_message(query).reply_text("That action was already recorded.")
        return
    await _query_message(query).reply_text(f"Recorded: {action}.")
    if action == "investigate":
        _spawn(
            context,
            _research_and_notify(context.bot, _chat_id(update), db, settings, signal_id),
        )


def _feedback_sync(session, action: str, signal_id: str, user_id: int) -> str:
    try:
        signal = session.get(Signal, uuid.UUID(signal_id))
    except ValueError:
        return "missing"
    if signal is None:
        return "missing"
    decision = {
        "save": FeedbackDecision.SAVE.value,
        "reject": FeedbackDecision.REJECT.value,
        "investigate": FeedbackDecision.INVESTIGATE.value,
    }[action]
    existing = session.scalar(
        select(Feedback).where(
            Feedback.signal_id == signal.id,
            Feedback.decision == decision,
            Feedback.telegram_user_id == user_id,
        )
    )
    if existing is not None:
        return "already"
    session.add(
        Feedback(
            signal_id=signal.id,
            decision=decision,
            telegram_user_id=user_id,
            reason="Telegram inline action",
        )
    )
    if action == "save":
        signal.status = SignalStatus.SAVED.value
    elif action == "reject":
        signal.status = SignalStatus.REJECTED.value
    elif action == "investigate":
        signal.status = SignalStatus.SHORTLISTED.value
    session.flush()
    return "recorded"


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("telegram_handler_error", exc_info=context.error)


def build_application(settings: Settings, db: Database) -> Application:
    if not settings.telegram_bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not configured")
    application = Application.builder().token(settings.telegram_bot_token).build()
    application.bot_data["settings"] = settings
    application.bot_data["db"] = db
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("briefing", briefing_command))
    application.add_handler(CommandHandler("research", research_command))
    application.add_handler(CommandHandler("connections", connections_command))
    application.add_handler(CommandHandler("challenge", challenge_command))
    application.add_handler(CommandHandler("saved", saved_command))
    application.add_handler(CommandHandler("trending", trending_command))
    application.add_handler(CommandHandler("budget", budget_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_error_handler(error_handler)
    return application


def run_bot(settings: Settings, db: Database) -> None:
    application = build_application(settings, db)
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=False,
    )
