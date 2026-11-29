"""Daily briefing composition and delivery.

The briefing is plain text so no untrusted article title can inject HTML or
Markdown. URLs remain clickable in Telegram. Messages are split safely.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.budget import BudgetManager
from ..config import Settings
from ..dates import format_ist
from ..enums import SignalStatus
from ..models import Hypothesis, PostCandidate, ResearchReport, Signal
from .formatting import clean_text, split_message


def build_briefing(session: Session, settings: Settings, *, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    budget = BudgetManager(session, settings).status(now)
    reports = list(
        session.scalars(
            select(ResearchReport)
            .where(ResearchReport.created_at >= now - timedelta(hours=24))
            .order_by(ResearchReport.created_at.desc())
            .limit(6)
        )
    )
    lines = [
        "PROJECT SIGNAL — DAILY BRIEFING",
        f"Generated: {format_ist(now, settings.tz)}",
        (
            f"AI budget: ${budget.spent_usd:.4f} spent / ${budget.monthly_limit_usd:.2f} limit "
            f"(stop at ${budget.stop_threshold_usd:.2f}); unknown-cost calls: {budget.unknown_cost_calls}"
        ),
        "",
    ]
    if not reports:
        signals = list(
            session.scalars(
                select(Signal)
                .where(Signal.status == SignalStatus.SHORTLISTED.value)
                .order_by(Signal.total_rank_score.desc())
                .limit(5)
            )
        )
        if not signals:
            lines.append("No briefing is available yet. Run collection and ranking first.")
            return "\n".join(lines)
        lines.append("No research report is ready; showing top-ranked candidate signals.")
        for index, signal in enumerate(signals, start=1):
            lines.extend(
                [
                    "",
                    f"[{index}] {clean_text(signal.title)}",
                    f"Category: {signal.category} | Rank: {signal.total_rank_score:.2f} | Status: {signal.status}",
                    clean_text(signal.summary)[:600],
                ]
            )
        return "\n".join(lines)

    for index, report in enumerate(reports, start=1):
        report_signal = session.get(Signal, report.signal_id) if report.signal_id else None
        hypotheses = list(
            session.scalars(
                select(Hypothesis)
                .where(Hypothesis.report_id == report.id)
                .order_by(Hypothesis.created_at)
            )
        )
        lines.extend(
            [
                "",
                f"[{index}] {clean_text(report.title)}",
                f"Status: {report.status} | Generated: {format_ist(report.created_at, settings.tz)}",
                "",
                clean_text(report.executive_summary)[:1200],
            ]
        )
        sources = (report.model_metadata_json or {}).get("source_links") or []
        if sources:
            lines.append("Sources:")
            lines.extend(f"  - {clean_text(url)}" for url in sources[:6])
        if hypotheses:
            lines.append("Hypotheses:")
            for hypothesis in hypotheses:
                verdict = (hypothesis.skeptic_json or {}).get("verdict", "not reviewed")
                lines.append(
                    f"  - [{hypothesis.status}/{verdict}] {clean_text(hypothesis.statement)}"
                )
        drafts = list(
            session.scalars(
                select(PostCandidate).where(PostCandidate.report_id == report.id).limit(3)
            )
        )
        if drafts:
            lines.append("Draft posts for human review (never auto-published):")
            for draft in drafts:
                lines.append(f"  - {draft.style}: {clean_text(draft.post_text)[:280]}")
        if report_signal is not None:
            lines.append(
                f"Actions: /connections {report_signal.id}  "
                "/challenge <hypothesis_id>  /saved"
            )

    lines.extend(
        [
            "",
            "Limitations: confidence labels are analyst estimates, not probabilities. "
            "Verify consequential claims against primary sources. No automatic X publishing exists.",
        ]
    )
    return "\n".join(lines)


async def send_briefing(
    settings: Settings,
    text: str,
    signals: list[tuple[str, str]] | None = None,
) -> int:
    from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

    if not settings.telegram_bot_token or not settings.allowed_telegram_user_ids:
        return 0
    sent = 0
    async with Bot(token=settings.telegram_bot_token) as bot:
        for chat_id in sorted(settings.allowed_telegram_user_ids):
            for chunk in split_message(text):
                await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    disable_web_page_preview=True,
                )
                sent += 1
            for signal_id, title in (signals or [])[:5]:
                keyboard = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("Save", callback_data=f"save:{signal_id}"),
                            InlineKeyboardButton("Reject", callback_data=f"reject:{signal_id}"),
                            InlineKeyboardButton(
                                "Investigate", callback_data=f"investigate:{signal_id}"
                            ),
                        ]
                    ]
                )
                await bot.send_message(
                    chat_id=chat_id,
                    text=f"Action for: {clean_text(title)[:160]}",
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
                sent += 1
    return sent
