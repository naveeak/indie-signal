"""Article text extraction with a standard-library fallback.

``trafilatura`` is used when available. If it is missing or fails, a small
HTMLParser-based fallback keeps ingestion working without executing or
trusting any retrieved markup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

from ..dates import parse_datetime
from ..discovery.normalize import normalize_text


@dataclass(frozen=True)
class ExtractedArticle:
    title: str | None
    text: str | None
    author: str | None = None
    language: str | None = None
    published_at: object | None = None


class _FallbackParser(HTMLParser):
    _SKIP_TAGS = {"script", "style", "noscript", "nav", "footer", "header", "aside", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # type: ignore[no-untyped-def]
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif self._skip_depth == 0:
            self._text_parts.append(data)

    @property
    def title(self) -> str | None:
        value = normalize_text(" ".join(self._title_parts))
        return value or None

    @property
    def text(self) -> str:
        return normalize_text(" ".join(self._text_parts))


def _fallback_extract(html: str) -> ExtractedArticle:
    parser = _FallbackParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # pragma: no cover - malformed HTML is tolerated
        return ExtractedArticle(title=None, text=None)
    text = parser.text
    return ExtractedArticle(title=parser.title, text=text or None)


def extract_article(html: str | None, url: str) -> ExtractedArticle:
    if not html or not html.strip():
        return ExtractedArticle(title=None, text=None)
    try:
        import trafilatura

        extracted = trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=False,
            favor_recall=True,
        )
        metadata = trafilatura.extract_metadata(html, default_url=url)
        title = getattr(metadata, "title", None) if metadata else None
        author = getattr(metadata, "author", None) if metadata else None
        language = getattr(metadata, "language", None) if metadata else None
        date_value = getattr(metadata, "date", None) if metadata else None
        text = normalize_text(extracted) if extracted else None
        if not text:
            fallback = _fallback_extract(html)
            text = fallback.text
            title = title or fallback.title
        return ExtractedArticle(
            title=normalize_text(title) or None,
            text=text,
            author=normalize_text(author) or None,
            language=language or None,
            published_at=parse_datetime(date_value),
        )
    except Exception:
        return _fallback_extract(html)


_TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(html: str | None) -> str:
    if not html:
        return ""
    return normalize_text(_TAG_RE.sub(" ", html))
