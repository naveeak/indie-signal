"""SSRF-hardened HTTP retrieval.

Rules enforced here:

* only ``http`` and ``https``;
* no credentials in the URL;
* only ports 80/443;
* hostname resolution is re-checked before every request and redirect;
* every resolved address must be globally routable (no loopback, private,
  link-local, multicast, reserved or unspecified ranges);
* redirects are followed manually and re-validated;
* response size, timeout and content type are bounded;
* per-domain and global request budgets are applied.

Residual risk: DNS can change between our lookup and the socket connect
(DNS rebinding). Pinning the validated IP at connect time would require a
custom network backend; this is documented as a known limitation.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..config import Settings
from ..logging import get_logger

logger = get_logger(__name__)

Resolver = Callable[[str, int], list[str]]
Clock = Callable[[], float]
Sleeper = Callable[[float], None]

DEFAULT_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "text/xml",
        "application/xml",
        "application/rss+xml",
        "application/atom+xml",
        "application/json",
    }
)
ALLOWED_PORTS = frozenset({80, 443})
USER_AGENT = "ProjectSignal/0.1 (+private research assistant; contact via owner)"


class FetchError(RuntimeError):
    """Base class for retrieval failures."""


class SSRFError(FetchError):
    """A URL or resolved address is not permitted."""


class TooManyRedirects(FetchError):
    pass


class ResponseTooLarge(FetchError):
    pass


class UnsupportedContentType(FetchError):
    pass


class HTTPStatusError(FetchError):
    def __init__(self, status_code: int, url: str) -> None:
        super().__init__(f"HTTP {status_code} for {url}")
        self.status_code = status_code
        self.url = url


@dataclass(frozen=True)
class FetchResult:
    url: str
    status_code: int
    content: bytes
    content_type: str
    headers: dict[str, str]

    @property
    def text(self) -> str:
        charset = "utf-8"
        match = re.search(r"charset=([\w\-]+)", self.headers.get("content-type", ""), re.I)
        if match:
            charset = match.group(1)
        try:
            return self.content.decode(charset, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


def default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def is_public_address(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    return bool(parsed.is_global)


class RateLimiter:
    """Sliding-window limiter with separate global and per-domain budgets."""

    def __init__(
        self,
        global_per_minute: int,
        domain_per_minute: int,
        *,
        clock: Clock = time.monotonic,
        sleeper: Sleeper = time.sleep,
        window_seconds: float = 60.0,
    ) -> None:
        self._global_limit = global_per_minute
        self._domain_limit = domain_per_minute
        self._clock = clock
        self._sleeper = sleeper
        self._window = window_seconds
        self._lock = threading.Lock()
        self._global: deque[float] = deque()
        self._domains: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        while self._global and self._global[0] <= cutoff:
            self._global.popleft()
        for domain in list(self._domains):
            queue = self._domains[domain]
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if not queue:
                del self._domains[domain]

    def acquire(self, domain: str) -> None:
        while True:
            with self._lock:
                now = self._clock()
                self._prune(now)
                domain_queue = self._domains[domain]
                if (
                    len(self._global) < self._global_limit
                    and len(domain_queue) < self._domain_limit
                ):
                    self._global.append(now)
                    domain_queue.append(now)
                    return
                waits: list[float] = []
                if len(self._global) >= self._global_limit and self._global:
                    waits.append(self._global[0] + self._window - now)
                if len(domain_queue) >= self._domain_limit and domain_queue:
                    waits.append(domain_queue[0] + self._window - now)
                wait = max(0.001, min(waits)) if waits else 0.001
            self._sleeper(wait)


class SafeHttpClient:
    def __init__(
        self,
        settings: Settings,
        *,
        resolver: Resolver = default_resolver,
        transport: httpx.BaseTransport | None = None,
        limiter: RateLimiter | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._settings = settings
        self._resolver = resolver
        self._limiter = limiter or RateLimiter(
            settings.http_global_requests_per_minute,
            settings.http_domain_requests_per_minute,
        )
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": USER_AGENT},
        )

    def __enter__(self) -> SafeHttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _validate_url(self, url: str) -> tuple[str, int]:
        parts = urlsplit(url.strip())
        if parts.scheme.lower() not in {"http", "https"}:
            raise SSRFError("only http and https URLs are allowed")
        if parts.username or parts.password:
            raise SSRFError("URL must not contain credentials")
        host = parts.hostname
        if not host:
            raise SSRFError("URL has no hostname")
        host = host.lower().rstrip(".")
        if host in {"localhost", "localhost.localdomain"} or host.endswith(
            (".local", ".internal", ".localhost")
        ):
            raise SSRFError(f"hostname is not permitted: {host}")
        try:
            port = parts.port
        except ValueError as exc:
            raise SSRFError("invalid port") from exc
        if port is None:
            port = 443 if parts.scheme.lower() == "https" else 80
        if port not in ALLOWED_PORTS:
            raise SSRFError(f"port is not permitted: {port}")
        return host, port

    def _resolve_and_check(self, host: str, port: int) -> list[str]:
        try:
            addresses = self._resolver(host, port)
        except OSError as exc:
            raise FetchError(f"DNS resolution failed for {host}") from exc
        if not addresses:
            raise SSRFError(f"hostname did not resolve: {host}")
        for address in addresses:
            if not is_public_address(address):
                raise SSRFError(f"resolved address is not public: {address}")
        return addresses

    def fetch(
        self,
        url: str,
        *,
        max_bytes: int | None = None,
        allowed_content_types: frozenset[str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        limit = max_bytes or self._settings.max_article_bytes
        allowed = allowed_content_types or DEFAULT_CONTENT_TYPES
        current = url
        for redirect_count in range(self._settings.max_redirects + 1):
            host, port = self._validate_url(current)
            self._resolve_and_check(host, port)
            self._limiter.acquire(host)
            try:
                with self._client.stream("GET", current, headers=headers or {}) as response:
                    status = response.status_code
                    if status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(f"redirect without Location from {current}")
                        if redirect_count >= self._settings.max_redirects:
                            raise TooManyRedirects(
                                f"more than {self._settings.max_redirects} redirects"
                            )
                        current = urljoin(current, location)
                        continue
                    if status >= 400:
                        raise HTTPStatusError(status, current)
                    content_type = (
                        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    )
                    if content_type and content_type not in allowed:
                        raise UnsupportedContentType(f"unsupported content type: {content_type}")
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > limit:
                        raise ResponseTooLarge(f"declared size {declared} exceeds {limit}")
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise ResponseTooLarge(f"response exceeds {limit} bytes")
                        chunks.append(chunk)
                    return FetchResult(
                        url=current,
                        status_code=status,
                        content=b"".join(chunks),
                        content_type=content_type,
                        headers=dict(response.headers),
                    )
            except httpx.TimeoutException as exc:
                raise FetchError(f"timeout fetching {current}") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"HTTP error fetching {current}: {exc}") from exc
        raise TooManyRedirects("redirect limit exceeded")

    def fetch_json(self, url: str, **kwargs: Any) -> Any:
        result = self.fetch(
            url,
            allowed_content_types=frozenset({"application/json", "text/json", "text/plain"}),
            **kwargs,
        )
        try:
            return result.json()
        except json.JSONDecodeError as exc:
            raise FetchError(f"invalid JSON from {url}") from exc

    def fetch_text(self, url: str, **kwargs: Any) -> str:
        return self.fetch(url, **kwargs).text


def build_client(settings: Settings, **kwargs: Any) -> SafeHttpClient:
    return SafeHttpClient(settings, **kwargs)
