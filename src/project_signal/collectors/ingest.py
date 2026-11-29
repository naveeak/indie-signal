"""Ingestion: collect, canonicalise, retrieve, extract and deduplicate.

Every stored document carries a canonical source URL, publisher when known,
publication timestamp when known, retrieval timestamp, content hash and
extraction status. Re-running ingestion is idempotent thanks to the unique
constraints on ``sources.url`` and ``(documents.source_id, content_hash)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..dates import ensure_utc, parse_datetime
from ..db import Database
from ..discovery.normalize import (
    InvalidURLError,
    canonicalize_url,
    content_hash,
    domain_of,
    fallback_hash,
    truncate,
)
from ..enums import ExtractionStatus, SourceType
from ..fetching.extractor import extract_article
from ..fetching.safe_http import FetchError, SafeHttpClient
from ..logging import get_logger
from ..models import Document, Source, utcnow
from .base import CollectedItem, CollectorError
from .gdelt import GDELTCollector
from .registry import SourceRegistry
from .rss import RSSCollector

logger = get_logger(__name__)


@dataclass
class IngestStats:
    items_seen: int = 0
    sources_created: int = 0
    documents_created: int = 0
    duplicates: int = 0
    invalid_urls: int = 0
    fetch_failures: int = 0
    fetches_attempted: int = 0
    collector_errors: int = 0
    created_documents: list[Document] = field(default_factory=list)

    def as_dict(self) -> dict[str, int]:
        return {
            "items_seen": self.items_seen,
            "sources_created": self.sources_created,
            "documents_created": self.documents_created,
            "duplicates": self.duplicates,
            "invalid_urls": self.invalid_urls,
            "fetch_failures": self.fetch_failures,
            "fetches_attempted": self.fetches_attempted,
            "collector_errors": self.collector_errors,
        }


class IngestionService:
    def __init__(
        self,
        settings: Settings,
        client: SafeHttpClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or SafeHttpClient(settings)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def ingest_items(
        self, session: Session, items: list[CollectedItem], stats: IngestStats | None = None
    ) -> IngestStats:
        stats = stats or IngestStats()
        seen_urls: set[str] = set()
        for item in items:
            stats.items_seen += 1
            try:
                canonical = canonicalize_url(item.url)
            except InvalidURLError as exc:
                stats.invalid_urls += 1
                logger.warning("ingest_invalid_url", extra={"url": item.url, "error": str(exc)})
                continue
            if canonical in seen_urls:
                stats.duplicates += 1
                continue
            seen_urls.add(canonical)

            source = self._get_or_create_source(session, canonical, item, stats)
            document = self._build_document(session, source, canonical, item, stats)
            if document is None:
                continue
            stats.created_documents.append(document)
        return stats

    def _get_or_create_source(
        self,
        session: Session,
        canonical: str,
        item: CollectedItem,
        stats: IngestStats,
    ) -> Source:
        existing = session.scalar(select(Source).where(Source.url == canonical))
        if existing is not None:
            return existing
        source_type = item.source_type
        if source_type not in {member.value for member in SourceType}:
            source_type = SourceType.NEWS.value
        source = Source(
            url=canonical,
            domain=domain_of(canonical) or "unknown",
            publisher=item.publisher or domain_of(canonical) or None,
            source_type=source_type,
            reliability_notes=item.reliability_notes,
        )
        try:
            with session.begin_nested():
                session.add(source)
                session.flush()
            stats.sources_created += 1
            return source
        except IntegrityError:
            existing = session.scalar(select(Source).where(Source.url == canonical))
            if existing is None:  # pragma: no cover - defensive
                raise
            return existing

    def _build_document(
        self,
        session: Session,
        source: Source,
        canonical: str,
        item: CollectedItem,
        stats: IngestStats,
    ) -> Document | None:
        title = item.title
        author = item.author
        published_at = item.published_at
        language = item.language
        text: str | None = None
        status = ExtractionStatus.METADATA_ONLY.value
        http_status: int | None = None
        metadata: dict[str, object] = dict(item.metadata)
        metadata["collector_summary"] = item.summary

        should_fetch = self._settings.fetch_full_text and (
            stats.fetches_attempted < self._settings.max_fetches_per_run
        )
        if should_fetch:
            stats.fetches_attempted += 1
            try:
                result = self._client.fetch(canonical)
                http_status = result.status_code
                article = extract_article(result.text, canonical)
                title = article.title or title
                author = author or article.author
                language = language or article.language
                published_at = published_at or parse_datetime(article.published_at)
                text = truncate(article.text, self._settings.extracted_text_max_chars)
                if text and len(text) >= 200:
                    status = ExtractionStatus.EXTRACTED.value
                elif text:
                    status = ExtractionStatus.FETCHED.value
                else:
                    status = ExtractionStatus.FETCHED.value
                metadata["fetch"] = {
                    "final_url": result.url,
                    "content_type": result.content_type,
                }
            except FetchError as exc:
                stats.fetch_failures += 1
                status = ExtractionStatus.FAILED.value
                metadata["fetch_error"] = str(exc)
                logger.warning(
                    "document_fetch_failed",
                    extra={"url": canonical, "error": str(exc)},
                )
        elif self._settings.fetch_full_text:
            metadata["fetch_skipped"] = "per-run fetch budget exhausted"

        digest = (
            content_hash(text)
            if text
            else fallback_hash(title, item.summary, canonical, str(published_at or ""))
        )

        existing = session.scalar(
            select(Document).where(Document.source_id == source.id, Document.content_hash == digest)
        )
        if existing is not None:
            stats.duplicates += 1
            return None

        document = Document(
            source_id=source.id,
            title=title or None,
            author=author or None,
            published_at=ensure_utc(published_at) if published_at else None,
            retrieved_at=utcnow(),
            content_hash=digest,
            extracted_text=text,
            extraction_status=status,
            language=language or None,
            http_status=http_status,
            metadata_json=metadata,
        )
        try:
            with session.begin_nested():
                session.add(document)
                session.flush()
            stats.documents_created += 1
            return document
        except IntegrityError:
            stats.duplicates += 1
            return None


def run_collection(
    session: Session,
    settings: Settings,
    registry: SourceRegistry,
    *,
    client: SafeHttpClient | None = None,
    stats: IngestStats | None = None,
) -> IngestStats:
    """Collect from enabled RSS feeds and GDELT queries, then ingest."""
    stats = stats or IngestStats()
    http_client = client or SafeHttpClient(settings)
    owns = client is None
    items: list[CollectedItem] = []
    try:
        if settings.rss_enabled:
            rss = RSSCollector(settings, http_client)
            for feed in registry.rss:
                if not feed.enabled:
                    continue
                try:
                    feed_items = rss.collect(
                        feed.url,
                        publisher=feed.publisher,
                        source_type=feed.source_type,
                    )
                    for entry in feed_items:
                        entry = _with_notes(entry, feed.reliability_notes)
                        items.append(entry)
                except CollectorError as exc:
                    stats.collector_errors += 1
                    logger.warning(
                        "rss_collection_failed", extra={"feed": feed.url, "error": str(exc)}
                    )

        if settings.gdelt_enabled:
            gdelt = GDELTCollector(settings, http_client)
            for query in registry.gdelt:
                if not query.enabled:
                    continue
                try:
                    gdelt_items = gdelt.collect(query.query)
                    for entry in gdelt_items:
                        items.append(
                            _with_notes(entry, "GDELT discovery lead; verify with primary sources.")
                        )
                except CollectorError as exc:
                    stats.collector_errors += 1
                    logger.warning(
                        "gdelt_collection_failed",
                        extra={"query": query.query, "error": str(exc)},
                    )
        service = IngestionService(settings, client=http_client)
        return service.ingest_items(session, items, stats)
    finally:
        if owns:
            http_client.close()


def _with_notes(item: CollectedItem, notes: str | None) -> CollectedItem:
    if not notes:
        return item
    return CollectedItem(
        url=item.url,
        title=item.title,
        publisher=item.publisher,
        source_type=item.source_type,
        published_at=item.published_at,
        summary=item.summary,
        author=item.author,
        language=item.language,
        reliability_notes=notes,
        metadata=item.metadata,
    )


def ingest_items(
    db: Database,
    settings: Settings,
    items: list[CollectedItem],
    *,
    client: SafeHttpClient | None = None,
) -> IngestStats:
    service = IngestionService(settings, client=client)
    try:
        with db.session() as session:
            return service.ingest_items(session, items)
    finally:
        service.close()


def parse_timestamp(value: object) -> datetime | None:
    return parse_datetime(value)
