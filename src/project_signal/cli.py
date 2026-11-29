"""Command-line entry points for collection, research and operations."""

from __future__ import annotations

import argparse
import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select

from .ai.budget import BudgetManager
from .collectors.ingest import run_collection
from .collectors.registry import load_registry
from .config import get_settings
from .db import Database
from .discovery.signals import generate_candidate_signals
from .logging import configure_logging, get_logger
from .models import Base, Document, JobRun, ResearchReport, Signal
from .scheduler.jobs import (
    JobRunner,
    job_briefing,
    job_collect,
    job_connections,
    job_editorial,
    job_rank,
    job_research,
    job_retention,
    job_weekly,
)

logger = get_logger(__name__)


def _print(payload: object) -> None:
    print(json.dumps(payload, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    db = Database.from_settings(settings)

    parser = argparse.ArgumentParser(prog="signal", description="Project Signal")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Create tables directly (development only)")

    sub.add_parser("collect", help="Run one collection pass")
    sub.add_parser("rank", help="Generate candidate signals from unlinked documents")
    sub.add_parser("briefing", help="Print the current briefing")
    sub.add_parser("status", help="Print operational status")
    sub.add_parser("budget", help="Print AI budget status")
    sub.add_parser("worker", help="Run the scheduler worker")
    sub.add_parser("bot", help="Run the Telegram bot (long polling)")

    research = sub.add_parser("research", help="Run the research pipeline")
    research.add_argument("--signal-id", action="append", default=[])
    research.add_argument("--limit", type=int, default=3)

    run_job = sub.add_parser("run-job", help="Run a named job once")
    run_job.add_argument(
        "name",
        choices=[
            "collection",
            "ranking",
            "research",
            "connections",
            "editorial",
            "briefing",
            "weekly",
            "retention",
        ],
    )

    args = parser.parse_args(argv)

    if args.command == "init-db":
        db.create_all()
        _print({"status": "ok", "tables": sorted(Base.metadata.tables)})
        return 0

    if args.command == "collect":
        registry = load_registry(settings.source_registry_file)
        with db.session() as session:
            stats = run_collection(session, settings, registry)
        _print(stats.as_dict())
        return 0

    if args.command == "rank":
        with db.session() as session:
            signals = generate_candidate_signals(session, settings)
            _print(
                {
                    "signals": len(signals),
                    "shortlisted": sum(1 for signal in signals if signal.status == "shortlisted"),
                    "ids": [str(signal.id) for signal in signals],
                }
            )
        return 0

    if args.command == "research":
        ids = []
        for value in args.signal_id:
            try:
                ids.append(uuid.UUID(value))
            except ValueError:
                _print({"error": f"invalid signal id: {value}"})
                return 2
        with db.session() as session:
            result = job_research(session, settings, limit=args.limit, signal_ids=ids or None)
        _print(result)
        return 0

    if args.command == "briefing":
        from .telegram.briefing import build_briefing

        with db.session() as session:
            print(build_briefing(session, settings))
        return 0

    if args.command == "status":
        with db.session() as session:
            _print(_status_payload(session, settings))
        return 0

    if args.command == "budget":
        with db.session() as session:
            _print(BudgetManager(session, settings).status().as_dict())
        return 0

    if args.command == "worker":
        from .scheduler.scheduler import SignalScheduler

        registry = load_registry(settings.source_registry_file)
        SignalScheduler(db, settings, registry).run_forever()
        return 0

    if args.command == "bot":
        from .telegram.bot import run_bot

        run_bot(settings, db)
        return 0

    if args.command == "run-job":
        registry = load_registry(settings.source_registry_file)
        runner = JobRunner(db, settings)
        funcs = {
            "collection": lambda session: job_collect(session, settings, registry),
            "ranking": lambda session: job_rank(session, settings),
            "research": lambda session: job_research(session, settings),
            "connections": lambda session: job_connections(session, settings),
            "editorial": lambda session: job_editorial(session, settings),
            "briefing": lambda session: job_briefing(session, settings),
            "weekly": lambda session: job_weekly(session, settings),
            "retention": lambda session: job_retention(session, settings),
        }
        result = runner.run(
            args.name,
            f"manual-{uuid.uuid4().hex}",
            funcs[args.name],
        )
        _print(result)
        return 0

    parser.error("unknown command")
    return 2


def _status_payload(session, settings) -> dict[str, object]:
    budget = BudgetManager(session, settings).status()
    last_job = session.scalar(select(JobRun).order_by(JobRun.started_at.desc()).limit(1))
    return {
        "signals": session.scalar(select(func.count()).select_from(Signal)) or 0,
        "documents": session.scalar(select(func.count()).select_from(Document)) or 0,
        "research_reports": session.scalar(select(func.count()).select_from(ResearchReport)) or 0,
        "budget": budget.as_dict(),
        "last_job": (
            {
                "name": last_job.job_name,
                "status": last_job.status,
                "started_at": last_job.started_at.isoformat() if last_job.started_at else None,
                "finished_at": last_job.finished_at.isoformat() if last_job.finished_at else None,
                "error": last_job.error_summary,
            }
            if last_job
            else None
        ),
        "now": datetime.now(UTC).isoformat(),
    }


def worker_main() -> None:
    main(["worker"])


def bot_main() -> None:
    main(["bot"])


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
