"""URL canonicalisation, text normalisation and content hashing.

Deduplication depends on canonical URLs and stable content hashes. The rules
here are deliberately conservative: they remove obvious tracking noise but do
not rewrite paths in ways that could merge distinct articles.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PREFIXES = ("utm_",)
_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "gclsrc",
    "dclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "yclid",
    "_hsenc",
    "_hsmi",
    "mkt_tok",
    "ref_src",
    "ref_url",
    "spm",
}
_DEFAULT_PORTS = {"http": 80, "https": 443}
_WHITESPACE_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")


class InvalidURLError(ValueError):
    pass


def canonicalize_url(url: str) -> str:
    """Return a canonical http(s) URL or raise ``InvalidURLError``."""
    if not isinstance(url, str):
        raise InvalidURLError("URL must be a string")
    candidate = url.strip()
    if not candidate:
        raise InvalidURLError("URL is empty")
    if candidate.startswith("//"):
        candidate = "https:" + candidate
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise InvalidURLError(f"invalid URL: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise InvalidURLError(f"unsupported scheme: {scheme or '<none>'}")
    if not parts.hostname:
        raise InvalidURLError("URL has no hostname")
    if parts.username or parts.password:
        raise InvalidURLError("URL must not contain credentials")

    host = parts.hostname.lower().rstrip(".")
    if not host:
        raise InvalidURLError("URL has no hostname")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise InvalidURLError("invalid international hostname") from exc

    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidURLError(f"invalid port: {exc}") from exc
    netloc = host
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{host}:{port}"

    path = parts.path or "/"
    # Collapse duplicate slashes but preserve a single root slash.
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lower = key.lower()
        if lower in _TRACKING_PARAMS or lower.startswith(_TRACKING_PREFIXES):
            continue
        query_pairs.append((key, value))
    query_pairs.sort()
    query = urlencode(query_pairs, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text).strip()


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return normalize_text(_TAG_RE.sub(" ", text))


def content_hash(text: str | None) -> str:
    normalized = normalize_text(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def fallback_hash(*parts: str | None) -> str:
    """Hash a tuple of metadata fields when full text is unavailable."""
    joined = "\x1f".join(normalize_text(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def truncate(text: str | None, max_chars: int) -> str | None:
    if text is None:
        return None
    if len(text) <= max_chars:
        return text
    return text[:max_chars]
