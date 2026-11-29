from __future__ import annotations

import pytest

from project_signal.discovery.normalize import (
    InvalidURLError,
    canonicalize_url,
    content_hash,
    domain_of,
    fallback_hash,
    normalize_text,
)


def test_canonicalize_removes_tracking_and_fragment() -> None:
    url = "HTTPS://WWW.Example.COM:443/Path/?utm_source=x&b=2&a=1#section"
    assert canonicalize_url(url) == "https://www.example.com/Path?a=1&b=2"


def test_canonicalize_keeps_meaningful_query_and_default_path() -> None:
    assert canonicalize_url("https://example.com") == "https://example.com/"
    assert canonicalize_url("https://example.com/a/") == "https://example.com/a"
    assert canonicalize_url("https://example.com/a?q=hello+world") == "https://example.com/a?q=hello+world"


def test_canonicalize_accepts_scheme_relative() -> None:
    assert canonicalize_url("//example.com/x") == "https://example.com/x"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ftp://example.com/x",
        "file:///etc/passwd",
        "https://user:pass@example.com/x",
        "https:///nohost",
        "https://example.com:99999/x",
    ],
)
def test_canonicalize_rejects_bad_urls(url: str) -> None:
    with pytest.raises(InvalidURLError):
        canonicalize_url(url)


def test_domain_strips_www() -> None:
    assert domain_of("https://www.Example.com/a") == "example.com"
    assert domain_of("https://sub.example.com/a") == "sub.example.com"


def test_text_normalisation_and_hash_stability() -> None:
    assert normalize_text("  a \n b\tc ") == "a b c"
    assert content_hash("  a \n b\tc ") == content_hash("a b c")
    assert fallback_hash("a", "b") == fallback_hash(" a ", " b ")
    assert content_hash("a") != content_hash("b")
