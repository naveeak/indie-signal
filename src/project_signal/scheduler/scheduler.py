"""APScheduler wiring with persisted leases and idempotency keys.

The schedule is configurable and uses the configured timezone (Asia/Kolkata by
default). APScheduler's ``max_instances=1`` plus the database lease prevents
overlapping runs; daily idempotency keys prevent duplicate work after restarts.
"""

from __future__ import annotations

import threading
from datetime import datetime
from functools import partial
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from ..collectors.registry import SourceRegistry
from ..config import Settings
from ..db import Database
from ..logging import get_logger
from .jobs import (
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

_WEEKDAYS = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}


def parse_daily(value: str) -> tuple[int, int]:
    try:
        hour_text, minute_text = value.strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"invalid daily schedule {value!r}; expected HH:MM") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid daily schedule {value!r}")
    return hour, minute


def parse_weekly(value: str) -> tuple[int, int, int]:
    parts = value.strip().split()
    if len(parts) != 2:
        raise ValueError(f"invalid weekly schedule {value!r}; expected 'Sun HH:MM'")
    day = _WEEKDAYS.get(parts[0].lower())
    if day is None:
        raise ValueError(f"invalid weekday in {value!r}")
    hour, minute = parse_daily(parts[1])
    return day, hour, minute


class SignalScheduler:
    def __init__(self, db: Database, settings: Settings, registry: SourceRegistry) -> None:
        self._db = db
        self._settings = settings
        self._registry = registry
        self._tz = ZoneInfo(settings.tz)
        self.runner = JobRunner(db, settings)
        self.scheduler = BackgroundScheduler(timezone=self._tz)
        self._configure()

    def _configure(self) -> None:
        self._add_daily(
            "collection_overnight",
            self._settings.schedule_collection_overnight,
            partial(job_collect, settings=self._settings, registry=self._registry),
        )
        self._add_daily(
            "ranking",
            self._settings.schedule_ranking,
            partial(job_rank, settings=self._settings),
        )
        self._add_daily(
            "collection_incremental",
            self._settings.schedule_collection_incremental,
            partial(job_collect, settings=self._settings, registry=self._registry),
        )
        self._add_daily(
            "connections",
            self._settings.schedule_connections,
            partial(job_connections, settings=self._settings),
        )
        self._add_daily(
            "deep_research",
            self._settings.schedule_deep_research,
            partial(job_research, settings=self._settings),
        )
        self._add_daily(
            "editorial",
            self._settings.schedule_editorial,
            partial(job_editorial, settings=self._settings),
        )
        self._add_daily(
            "briefing",
            self._settings.schedule_briefing,
            partial(job_briefing, settings=self._settings),
        )
        self._add_daily(
            "retention",
            "03:15",
            partial(job_retention, settings=self._settings),
        )
        day, hour, minute = parse_weekly(self._settings.schedule_weekly)
        self.scheduler.add_job(
            lambda: self._run_weekly("weekly", partial(job_weekly, settings=self._settings)),
            trigger=CronTrigger(day_of_week=day, hour=hour, minute=minute, timezone=self._tz),
            id="weekly",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

    def _add_daily(self, name: str, schedule: str, func) -> None:
        hour, minute = parse_daily(schedule)
        self.scheduler.add_job(
            lambda name=name, func=func: self._run_daily(name, func),
            trigger=CronTrigger(hour=hour, minute=minute, timezone=self._tz),
            id=name,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

    def _run_daily(self, name: str, func) -> None:
        key = datetime.now(self._tz).date().isoformat()
        try:
            self.runner.run(name, key, func)
        except Exception:
            logger.exception("scheduled_job_failed", extra={"job": name})

    def _run_weekly(self, name: str, func) -> None:
        now = datetime.now(self._tz)
        year, week, _ = now.isocalendar()
        key = f"{year}-W{week:02d}"
        try:
            self.runner.run(name, key, func)
        except Exception:
            logger.exception("scheduled_job_failed", extra={"job": name})

    def start(self) -> None:
        self.scheduler.start()
        logger.info(
            "scheduler_started",
            extra={
                "timezone": self._settings.tz,
                "jobs": [job.id for job in self.scheduler.get_jobs()],
            },
        )

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def run_forever(self) -> None:
        self.start()
        stop = threading.Event()
        try:
            stop.wait()
        except (KeyboardInterrupt, SystemExit):
            logger.info("scheduler_stopping")
        finally:
            self.shutdown()
