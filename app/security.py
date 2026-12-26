"""URL validation helpers to reduce SSRF risk for monitored targets.

This module is shared by both the FastAPI service (when services are registered
or updated) and the worker (immediately before each HTTP health-check request).

Known prototype limitations:
- DNS rebinding (TOCTOU): A hostname resolved safely right before the request
  could theoretically resolve to a different IP milliseconds later when HTTPX
  opens the TCP socket. Preventing this completely requires custom transport
  IP pinning or an egress firewall/proxy.
- Hostnames that cannot be resolved at registration time are rejected.
"""

import ipaddress
import socket
from typing import Union
from urllib.parse import urlsplit, urlunsplit

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

ALLOWED_SCHEMES = {"http", "https"}
MAX_URL_LENGTH = 2048
BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")


class UnsafeURLError(ValueError):
    """Raised when a URL fails syntax, hostname, or resolved-IP safety checks."""


def _is_public_ip(ip: IPAddress) -> bool:
    """Return True only when an IP address is publicly routable."""
    # Unwrap IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1).
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False

    # Also catches ranges such as CGNAT (100.64.0.0/10) and TEST-NET blocks.
    return ip.is_global


def _parse_ip_literal(hostname: str) -> IPAddress | None:
    """Return an IP object if hostname is an IP literal, otherwise None."""
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        return None


def _assert_hostname_allowed(hostname: str) -> None:
    """Reject empty, local, internal, and non-public IP literal hostnames."""
    lowered = hostname.rstrip(".").lower()
    if not lowered:
        raise UnsafeURLError("URL must include a valid hostname.")

    if lowered in BLOCKED_HOSTNAMES or lowered.endswith(BLOCKED_SUFFIXES):
        raise UnsafeURLError(f"Monitoring local or internal hostname '{hostname}' is not allowed.")

    ip_literal = _parse_ip_literal(lowered)
    if ip_literal is not None and not _is_public_ip(ip_literal):
        raise UnsafeURLError(
            f"Monitoring non-public IP address '{ip_literal}' is not allowed."
        )


def _assert_resolved_ips_public(hostname: str, port: int) -> None:
    """Resolve hostname via DNS and ensure every returned IP address is public."""
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Hostname '{hostname}' could not be resolved: {exc}") from exc

    if not addr_info:
        raise UnsafeURLError(f"Hostname '{hostname}' did not resolve to any IP address.")

    for entry in addr_info:
        raw_ip = entry[4][0]
        # Strip IPv6 zone identifier (e.g. fe80::1%eth0) if present.
        clean_ip = raw_ip.split("%", 1)[0]
        ip_obj = ipaddress.ip_address(clean_ip)
        if not _is_public_ip(ip_obj):
            raise UnsafeURLError(
                f"Hostname '{hostname}' resolves to non-public IP address '{ip_obj}', "
                "which is not allowed."
            )


def validate_service_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    """Validate and normalize a service URL before saving or monitoring it."""
    if not isinstance(raw_url, str):
        raise UnsafeURLError("URL must be a string.")

    cleaned = raw_url.strip()
    if not cleaned:
        raise UnsafeURLError("URL must not be empty.")
    if len(cleaned) > MAX_URL_LENGTH:
        raise UnsafeURLError(f"URL must be at most {MAX_URL_LENGTH} characters long.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeURLError("URL scheme must be http or https.")

    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("URLs with embedded credentials are not allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise UnsafeURLError("URL must include a valid hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeURLError("URL port must be a valid integer between 1 and 65535.") from exc

    if port is None:
        port = 443 if scheme == "https" else 80

    _assert_hostname_allowed(hostname)

    # Always resolve non-literal hostnames when requested to block private DNS targets.
    if resolve_dns and _parse_ip_literal(hostname) is None:
        _assert_resolved_ips_public(hostname, port)

    # Rebuild normalized URL while preserving path and query and removing fragment.
    return urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))
