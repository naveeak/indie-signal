"""Configurable source registry loaded from JSON.

Keeping feeds and GDELT queries in a data file means the research worldview is
not hardcoded into prompts or application logic.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..enums import SourceType
from ..logging import get_logger

logger = get_logger(__name__)


class RegistryError(RuntimeError):
    pass


@dataclass(frozen=True)
class FeedSource:
    url: str
    publisher: str | None = None
    source_type: str = SourceType.NEWS.value
    enabled: bool = True
    reliability_notes: str | None = None


@dataclass(frozen=True)
class GdeltQuery:
    query: str
    label: str | None = None
    enabled: bool = True


@dataclass
class SourceRegistry:
    rss: list[FeedSource] = field(default_factory=list)
    gdelt: list[GdeltQuery] = field(default_factory=list)


def load_registry(path: Path) -> SourceRegistry:
    if not path.exists():
        logger.warning("source_registry_missing", extra={"path": str(path)})
        return SourceRegistry()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryError(f"cannot read source registry {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise RegistryError("source registry must be a JSON object")

    feeds: list[FeedSource] = []
    for entry in raw.get("rss", []):
        if isinstance(entry, str):
            entry = {"url": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            logger.warning("source_registry_bad_feed", extra={"entry": entry})
            continue
        source_type = entry.get("source_type", SourceType.NEWS.value)
        if source_type not in {member.value for member in SourceType}:
            logger.warning("source_registry_bad_type", extra={"source_type": source_type})
            source_type = SourceType.NEWS.value
        feeds.append(
            FeedSource(
                url=entry["url"],
                publisher=entry.get("publisher"),
                source_type=source_type,
                enabled=bool(entry.get("enabled", True)),
                reliability_notes=entry.get("reliability_notes"),
            )
        )

    queries: list[GdeltQuery] = []
    for entry in raw.get("gdelt", []):
        if isinstance(entry, str):
            entry = {"query": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("query"), str):
            logger.warning("source_registry_bad_query", extra={"entry": entry})
            continue
        queries.append(
            GdeltQuery(
                query=entry["query"],
                label=entry.get("label"),
                enabled=bool(entry.get("enabled", True)),
            )
        )
    return SourceRegistry(rss=feeds, gdelt=queries)
