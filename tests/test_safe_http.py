from __future__ import annotations

import httpx
import pytest

from project_signal.config import Settings
from project_signal.fetching.safe_http import (
    FetchError,
    HTTPStatusError,
    RateLimiter,
    ResponseTooLarge,
    SafeHttpClient,
    SSRFError,
    TooManyRedirects,
    UnsupportedContentType,
    is_public_address,
)

PUBLIC = "93.184.216.34"


def _resolver(host: str, port: int) -> list[str]:
    if host in {"127.0.0.1", "localhost"}:
        return ["127.0.0.1"]
    if host == "10.0.0.1":
        return ["10.0.0.1"]
    return [PUBLIC]


def _client(settings: Settings, handler, **kwargs) -> SafeHttpClient:
    return SafeHttpClient(
        settings,
        resolver=kwargs.pop("resolver", _resolver),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_is_public_address() -> None:
    assert is_public_address("8.8.8.8")
    assert not is_public_address("127.0.0.1")
    assert not is_public_address("10.0.0.1")
    assert not is_public_address("169.254.1.1")
    assert not is_public_address("::1")
    assert not is_public_address("not-an-ip")


def test_fetch_success(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"<html>hello</html>", headers={"content-type": "text/html; charset=utf-8"}
        )

    with _client(settings, handler) as client:
        result = client.fetch("https://example.com/a")
    assert result.status_code == 200
    assert "hello" in result.text
    assert result.content_type == "text/html"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a",
        "https://user:pass@example.com/a",
        "https://example.com:8080/a",
        "http://localhost/a",
        "http://10.0.0.1/a",
    ],
)
def test_rejects_unsafe_urls(settings: Settings, url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("request should not be sent")

    with _client(settings, handler) as client:
        with pytest.raises(SSRFError):
            client.fetch(url)


def test_redirect_is_revalidated(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        raise AssertionError("private redirect should not be fetched")

    with _client(settings, handler) as client:
        with pytest.raises(SSRFError):
            client.fetch("https://example.com/start")


def test_redirect_limit(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/next"})

    limited = settings.model_copy(update={"max_redirects": 1})
    with _client(limited, handler) as client:
        with pytest.raises(TooManyRedirects):
            client.fetch("https://example.com/start")


def test_response_size_limit(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 500, headers={"content-type": "text/html"})

    limited = settings.model_copy(update={"max_article_bytes": 100})
    with _client(limited, handler) as client:
        with pytest.raises(ResponseTooLarge):
            client.fetch("https://example.com/a")


def test_content_type_limit(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"binary", headers={"content-type": "application/octet-stream"}
        )

    with _client(settings, handler) as client:
        with pytest.raises(UnsupportedContentType):
            client.fetch("https://example.com/a")


def test_timeout_is_wrapped(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("too slow")

    with _client(settings, handler) as client:
        with pytest.raises(FetchError):
            client.fetch("https://example.com/a")


def test_http_error_status(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"missing")

    with _client(settings, handler) as client:
        with pytest.raises(HTTPStatusError):
            client.fetch("https://example.com/a")


def test_rate_limiter_sleeps(settings: Settings) -> None:
    clock = [0.0]
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    limiter = RateLimiter(
        1, 1, clock=lambda: clock[0], sleeper=sleeper, window_seconds=60
    )
    limiter.acquire("example.com")
    limiter.acquire("example.com")
    assert sleeps
    assert sleeps[0] > 0
