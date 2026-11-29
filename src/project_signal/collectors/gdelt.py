"""GDELT DOC 2.0 API adapter.

The adapter only reads public search results. It is deliberately thin so the
query set stays configurable in ``config/sources.json`` rather than being
hardcoded into prompts or code.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from ..config import Settings
from ..dates import parse_datetime
from ..discovery.normalize import strip_html
from ..enums import SourceType
from ..fetching.safe_http import SafeHttpClient
from ..logging import get_logger
from .base import CollectedItem, CollectorError

logger = get_logger(__name__)

GDELT_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"


class GDELTCollector:
    def __init__(self, settings: Settings, client: SafeHttpClient) -> None:
        self._settings = settings
        self._client = client

    def build_url(self, query: str, *, max_records: int | None = None) -> str:
        params = {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(max_records or self._settings.gdelt_max_records),
            "timespan": self._settings.gdelt_timespan,
            "sort": "hybridrel",
        }
        return f"{GDELT_ENDPOINT}?{urlencode(params)}"

    def collect(self, query: str, *, max_records: int | None = None) -> list[CollectedItem]:
        url = self.build_url(query, max_records=max_records)
        try:
            payload = self._client.fetch_json(url)
        except Exception as exc:
            raise CollectorError(f"GDELT request failed for {query!r}: {exc}") from exc

        if payload in (None, "", []):
            return []
        if not isinstance(payload, dict):
            raise CollectorError("GDELT returned an unexpected payload shape")
        articles = payload.get("articles") or []
        if not isinstance(articles, list):
            raise CollectorError("GDELT returned a non-list 'articles' field")

        items: list[CollectedItem] = []
        for article in articles:
            if not isinstance(article, dict):
                continue
            link = article.get("url")
            if not isinstance(link, str) or not link.strip():
                continue
            domain = article.get("domain")
            items.append(
                CollectedItem(
                    url=link.strip(),
                    title=strip_html(article.get("title")) or "(untitled GDELT result)",
                    publisher=domain if isinstance(domain, str) else None,
                    source_type=SourceType.NEWS.value,
                    published_at=parse_datetime(article.get("seendate")),
                    summary=None,
                    language=article.get("language")
                    if isinstance(article.get("language"), str)
                    else None,
                    metadata={
                        "collector": "gdelt",
                        "query": query,
                        "gdelt": _safe_gdelt_metadata(article),
                    },
                )
            )
        return items


def _safe_gdelt_metadata(article: dict[str, Any]) -> dict[str, Any]:
    keep = ("domain", "language", "sourcecountry", "socialimage", "seendate")
    return {key: article.get(key) for key in keep if key in article}
