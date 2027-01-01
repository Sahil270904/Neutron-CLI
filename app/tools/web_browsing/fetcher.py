"""HTTP client for web_fetch with SSRF protection and streaming size caps.

No third-party HTML/network library beyond ``httpx`` is needed here. Every
hop (including redirects) is validated before connecting:

  * only ``http`` / ``https`` URLs are allowed
  * the hostname is resolved via DNS and every resolved address is checked
    against private / loopback / link-local / reserved ranges
  * private-network access can be explicitly enabled with
    ``ALLOW_LOCAL_NETWORK_FETCH=true``

All failures raise :class:`FetchError` with a stable ``error_type`` so the
tool layer can return the documented structured JSON error payload.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "NeutronBot/1.0"

ALLOWED_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/json",
    }
)

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5

# Ranges that ipaddress does not always flag consistently across versions.
_EXTRA_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001:db8::/32"),
)


class FetchError(Exception):
    """Structured fetch failure (maps directly to the tool's error JSON)."""

    def __init__(self, error_type: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.status_code = status_code

    def to_payload(self, url: str) -> dict[str, object]:
        return {
            "ok": False,
            "url": url,
            "error_type": self.error_type,
            "status_code": self.status_code,
            "message": self.message,
        }


@dataclass(slots=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content_type: str
    text: str
    charset: str | None = None


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if ``ip`` is in a local/private/reserved range that must not be fetched."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    for network in _EXTRA_BLOCKED_NETWORKS:
        if network.version == ip.version and ip in network:
            return True
    return False


def _resolve_host(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve ``host`` to IP addresses (or parse it as an IP literal)."""
    literal = host.strip("[]").split("%")[0]
    try:
        return [ipaddress.ip_address(literal)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("network_error", f"Could not resolve host {host!r}: {exc}") from exc
    except OSError as exc:
        raise FetchError("network_error", f"Could not resolve host {host!r}: {exc}") from exc
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        raw = str(info[4][0]).split("%")[0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            continue
    if not addresses:
        raise FetchError("network_error", f"Host {host!r} did not resolve to any IP address.")
    return addresses


def validate_url(url: str, *, allow_local: bool = False) -> str:
    """Validate a URL's scheme/host and block private-network targets.

    Returns the cleaned URL string. Raises :class:`FetchError` with
    ``error_type`` ``invalid_url``, ``network_error`` or ``ssrf_blocked``.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise FetchError("invalid_url", "URL must not be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise FetchError("invalid_url", "URL must not contain whitespace.")
    try:
        parts = urlsplit(cleaned)
    except ValueError as exc:
        raise FetchError("invalid_url", f"Malformed URL: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise FetchError(
            "invalid_url",
            f"Only http:// and https:// URLs are supported (got {scheme or 'no scheme'!r}).",
        )
    host = parts.hostname
    if not host:
        raise FetchError("invalid_url", "URL is missing a hostname.")
    try:
        port = parts.port
    except ValueError as exc:
        raise FetchError("invalid_url", f"Invalid port in URL: {exc}") from exc
    if port is None:
        port = 443 if scheme == "https" else 80

    addresses = _resolve_host(host, port)
    if not allow_local:
        for ip in addresses:
            if is_blocked_ip(ip):
                raise FetchError(
                    "ssrf_blocked",
                    f"Access to local/private network address {ip} ({host}) is blocked. "
                    "Set ALLOW_LOCAL_NETWORK_FETCH=true to allow it.",
                )
    return cleaned


def _content_type_of(response: httpx.Response) -> str:
    return (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()


def fetch_url(
    url: str,
    *,
    allow_local: bool = False,
    timeout_sec: float = 15.0,
    max_bytes: int = 5_242_880,
) -> FetchResult:
    """Fetch ``url`` with manual redirect handling, SSRF checks and a size cap."""
    current = url
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.5",
    }
    timeout = httpx.Timeout(timeout_sec)
    try:
        with httpx.Client(follow_redirects=False, timeout=timeout, headers=headers) as client:
            for hop in range(_MAX_REDIRECTS + 1):
                validate_url(current, allow_local=allow_local)
                try:
                    with client.stream("GET", current) as response:
                        status = response.status_code
                        if status in _REDIRECT_STATUSES:
                            location = response.headers.get("location")
                            if not location:
                                raise FetchError(
                                    "http_error",
                                    f"HTTP {status} redirect without a Location header.",
                                    status,
                                )
                            if hop >= _MAX_REDIRECTS:
                                raise FetchError(
                                    "network_error",
                                    f"Too many redirects (more than {_MAX_REDIRECTS}).",
                                    status,
                                )
                            current = urljoin(current, location)
                            continue

                        if status >= 400:
                            reason = response.reason_phrase or "Error"
                            raise FetchError(
                                "http_error",
                                f"HTTP {status} {reason} for {current}",
                                status,
                            )

                        content_type = _content_type_of(response)
                        if content_type not in ALLOWED_CONTENT_TYPES:
                            raise FetchError(
                                "unsupported_content_type",
                                f"Unsupported content type: {content_type or 'missing'}. "
                                f"Supported: {', '.join(sorted(ALLOWED_CONTENT_TYPES))}.",
                                status,
                            )

                        chunks: list[bytes] = []
                        total = 0
                        for chunk in response.iter_bytes():
                            total += len(chunk)
                            if total > max_bytes:
                                raise FetchError(
                                    "network_error",
                                    f"Response exceeds the maximum download size of {max_bytes:,} bytes.",
                                    status,
                                )
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        charset = response.charset_encoding or "utf-8"
                        try:
                            text = body.decode(charset, errors="replace")
                        except LookupError:
                            text = body.decode("utf-8", errors="replace")
                        return FetchResult(
                            url=url,
                            final_url=str(response.url),
                            status_code=status,
                            content_type=content_type,
                            text=text,
                            charset=charset,
                        )
                except FetchError:
                    raise
                except httpx.TimeoutException as exc:
                    raise FetchError(
                        "timeout", f"Request timed out after {timeout_sec:g}s: {exc}"
                    ) from exc
                except httpx.InvalidURL as exc:
                    raise FetchError("invalid_url", f"Invalid URL: {exc}") from exc
                except httpx.HTTPError as exc:
                    raise FetchError("network_error", f"Network error while fetching: {exc}") from exc
    except FetchError:
        raise
    except httpx.InvalidURL as exc:
        raise FetchError("invalid_url", f"Invalid URL: {exc}") from exc
    except httpx.HTTPError as exc:
        raise FetchError("network_error", f"Network error while fetching: {exc}") from exc

    raise FetchError("network_error", "Request failed without a response.")
