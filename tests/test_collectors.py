from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from project_signal.collectors.base import CollectedItem, CollectorError
from project_signal.collectors.gdelt import GDELTCollector
from project_signal.collectors.ingest import IngestionService
from project_signal.collectors.registry import load_registry
from project_signal.collectors.rss import RSSCollector
from project_signal.config import Settings
from project_signal.db import Database
from project_signal.fetching.safe_http import FetchError, FetchResult
from project_signal.models import Document, Source

RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Example Feed</title><link>https://example.com</link>
<item>
  <title>India announces semiconductor policy</title>
  <link>/item-1</link>
  <pubDate>Wed, 02 Oct 2024 13:00:00 GMT</pubDate>
  <description>Official announcement summary</description>
  <author>Reporter</author>
</item>
</channel></rss>"""

HTML = (
    "<html><head><title>India semiconductor policy</title></head><body><p>"
    + ("India announced a new semiconductor policy with incentives. " * 30)
    + "</p></body></html>"
)


class FakeClient:
    def __init__(self, *, content: bytes = RSS_XML, json_payload=None, error=None):
        self.content = content
        self.json_payload = json_payload
        self.error = error
        self.fetched: list[str] = []

    def fetch(self, url: str, **kwargs) -> FetchResult:
        self.fetched.append(url)
        if self.error:
            raise self.error
        return FetchResult(
            url=url,
            status_code=200,
            content=self.content,
            content_type="text/html",
            headers={"content-type": "text/html"},
        )

    def fetch_json(self, url: str, **kwargs):
        if self.error:
            raise self.error
        return self.json_payload

    def close(self) -> None:
        pass


def test_rss_collector_parses_items(settings: Settings) -> None:
    collector = RSSCollector(settings, FakeClient())  # type: ignore[arg-type]
    items = collector.collect("https://example.com/feed.xml", publisher="Example")
    assert len(items) == 1
    item = items[0]
    assert item.url == "https://example.com/item-1"
    assert item.publisher == "Example"
    assert item.published_at is not None
    assert item.published_at.year == 2024
    assert "semiconductor" in item.title


def test_rss_collector_rejects_malformed_feed(settings: Settings) -> None:
    collector = RSSCollector(settings, FakeClient(content=b"<not-a-feed"))  # type: ignore[arg-type]
    with pytest.raises(CollectorError):
        collector.collect("https://example.com/feed.xml")


def test_gdelt_collector_parses_results(settings: Settings) -> None:
    payload = {
        "articles": [
            {
                "url": "https://example.com/a",
                "title": "Export controls tightened",
                "seendate": "20241128T120000Z",
                "domain": "example.com",
                "language": "English",
                "sourcecountry": "US",
            }
        ]
    }
    collector = GDELTCollector(settings, FakeClient(json_payload=payload))  # type: ignore[arg-type]
    items = collector.collect("semiconductor")
    assert len(items) == 1
    assert items[0].published_at is not None
    assert items[0].publisher == "example.com"


def test_registry_skips_invalid_entries(tmp_path) -> None:
    path = tmp_path / "sources.json"
    path.write_text(
        json.dumps(
            {
                "rss": [
                    {"url": "https://example.com/feed", "source_type": "official"},
                    {"url": "https://example.com/other", "source_type": "bogus"},
                    {"nope": True},
                ],
                "gdelt": ["query one", {"query": "query two"}],
            }
        ),
        encoding="utf-8",
    )
    registry = load_registry(path)
    assert len(registry.rss) == 2
    assert registry.rss[1].source_type == "news"
    assert len(registry.gdelt) == 2


def test_ingestion_is_idempotent_across_sessions(
    settings: Settings, db: Database
) -> None:
    item = CollectedItem(
        url="https://example.com/a?utm_source=newsletter",
        title="India semiconductor policy",
        publisher="Example",
        summary="summary",
    )
    with db.session() as session:
        first = IngestionService(settings, client=FakeClient(content=HTML.encode())).ingest_items(
            session, [item]
        )
    with db.session() as session:
        second = IngestionService(settings, client=FakeClient(content=HTML.encode())).ingest_items(
            session, [item]
        )
        documents = session.scalar(select(func.count()).select_from(Document))
        sources = session.scalar(select(func.count()).select_from(Source))
        stored = session.scalar(select(Document))
        source = session.scalar(select(Source))

    assert first.documents_created == 1
    assert second.documents_created == 0
    assert second.duplicates == 1
    assert documents == 1
    assert sources == 1
    assert source is not None and source.url == "https://example.com/a"
    assert stored is not None
    assert stored.content_hash
    assert stored.retrieved_at is not None
    assert stored.extraction_status == "extracted"


def test_ingestion_stores_failed_fetch_with_provenance(
    settings: Settings, db: Database
) -> None:
    item = CollectedItem(url="https://example.com/fail", title="Failed", publisher="Example")
    with db.session() as session:
        stats = IngestionService(
            settings, client=FakeClient(error=FetchError("boom"))
        ).ingest_items(session, [item])
        document = session.scalar(select(Document))

    assert stats.documents_created == 1
    assert stats.fetch_failures == 1
    assert document is not None
    assert document.extraction_status == "failed"
    assert document.content_hash
    assert document.retrieved_at is not None
    assert "boom" in str(document.metadata_json.get("fetch_error"))


def test_ingestion_skips_invalid_urls(settings: Settings, db: Database) -> None:
    with db.session() as session:
        stats = IngestionService(settings, client=FakeClient()).ingest_items(
            session, [CollectedItem(url="file:///etc/passwd", title="bad")]
        )
    assert stats.invalid_urls == 1
    assert stats.documents_created == 0
