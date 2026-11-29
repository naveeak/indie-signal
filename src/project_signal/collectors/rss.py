"""RSS/Atom collector built on ``feedparser``.

Feed bytes are fetched through :class:`SafeHttpClient`, so the same SSRF,
size and timeout rules apply to feeds as to articles.
"""

from __future__ import annotations

from urllib.parse import urljoin

import feedparser

from ..config import Settings
from ..dates import parse_datetime
from ..discovery.normalize import strip_html
from ..enums import SourceType
from ..fetching.safe_http import SafeHttpClient
from ..logging import get_logger
from .base import CollectedItem, CollectorError

logger = get_logger(__name__)

FEED_CONTENT_TYPES = frozenset(
    {
        "application/rss+xml",
        "application/atom+xml",
        "application/xml",
        "text/xml",
        "text/html",
        "text/plain",
        "application/json",
    }
)


class RSSCollector:
    def __init__(self, settings: Settings, client: SafeHttpClient) -> None:
        self._settings = settings
        self._client = client

    def collect(
        self,
        feed_url: str,
        *,
        publisher: str | None = None,
        source_type: str = SourceType.NEWS.value,
        max_items: int | None = None,
    ) -> list[CollectedItem]:
        try:
            result = self._client.fetch(feed_url, allowed_content_types=FEED_CONTENT_TYPES)
        except Exception as exc:
            raise CollectorError(f"failed to fetch feed {feed_url}: {exc}") from exc

        parsed = feedparser.parse(result.content)
        entries = list(parsed.get("entries") or [])
        if not entries:
            if parsed.get("bozo"):
                raise CollectorError(f"malformed feed {feed_url}: {parsed.get('bozo_exception')}")
            return []

        if parsed.get("bozo"):
            logger.warning(
                "feed_parse_warning",
                extra={"feed_url": feed_url, "error": str(parsed.get("bozo_exception"))},
            )

        feed_meta = parsed.get("feed") or {}
        feed_publisher = publisher or feed_meta.get("title") or None
        feed_language = feed_meta.get("language") or None
        limit = max_items or self._settings.rss_max_items_per_feed

        items: list[CollectedItem] = []
        for entry in entries[:limit]:
            link = entry.get("link")
            if not isinstance(link, str) or not link.strip():
                continue
            title = entry.get("title") or ""
            if not isinstance(title, str):
                title = str(title)
            published = (
                entry.get("published_parsed")
                or entry.get("updated_parsed")
                or entry.get("published")
                or entry.get("updated")
            )
            summary = entry.get("summary") or entry.get("description") or ""
            author = entry.get("author") or None
            items.append(
                CollectedItem(
                    url=urljoin(feed_url, link.strip()),
                    title=strip_html(title),
                    publisher=feed_publisher,
                    source_type=source_type,
                    published_at=parse_datetime(published),
                    summary=strip_html(summary) or None,
                    author=author if isinstance(author, str) else None,
                    language=entry.get("language") or feed_language,
                    metadata={
                        "collector": "rss",
                        "feed_url": feed_url,
                        "feed_title": feed_meta.get("title"),
                        "entry_id": entry.get("id"),
                    },
                )
            )
        return items
