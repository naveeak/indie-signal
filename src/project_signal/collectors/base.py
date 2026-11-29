"""Collector interfaces and shared types."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..enums import SourceType


class CollectorError(RuntimeError):
    pass


@dataclass(frozen=True)
class CollectedItem:
    url: str
    title: str
    publisher: str | None = None
    source_type: str = SourceType.NEWS.value
    published_at: datetime | None = None
    summary: str | None = None
    author: str | None = None
    language: str | None = None
    reliability_notes: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class Collector(Protocol):
    def collect(self, **kwargs: Any) -> list[CollectedItem]: ...
