"""SSRF-safe HTTPS validation and redirect handling for remote database/JSON URL fetching."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

_FORBIDDEN_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}
_FORBIDDEN_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_forbidden_ip(raw_ip: str) -> bool:
    """Return True if an IP belongs to private, loopback, link-local, metadata, or reserved space."""
    try:
        addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET:
        return True
    return False


def normalize_github_blob_url(uri: str) -> str:
    """Convert a public https://github.com/.../blob/... URL into raw.githubusercontent.com."""
    cleaned = (uri or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() == "https" and (parsed.hostname or "").lower() == "github.com":
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 4 and parts[2] == "blob":
            raw_path = "/" + "/".join([parts[0], parts[1], *parts[3:]])
            return parsed._replace(
                netloc="raw.githubusercontent.com",
                path=raw_path,
                query="",
                fragment="",
            ).geturl()
    return cleaned


def validate_public_https_url(url: str) -> str:
    """Enforce HTTPS-only remote fetches and block private/internal/loopback/metadata targets."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme != "https":
        raise ValueError(f"Only HTTPS remote URLs are allowed (got '{scheme or 'none'}').")
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in remote HTTPS URLs are not allowed.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("Remote URL must include a valid public hostname.")
    if hostname in _FORBIDDEN_HOSTNAMES or hostname.endswith(_FORBIDDEN_SUFFIXES):
        raise ValueError(f"Blocked internal/private hostname: {hostname}")

    # Literal IP check first
    try:
        ipaddress.ip_address(hostname)
        if _is_forbidden_ip(hostname):
            raise ValueError(f"Blocked private or internal IP address: {hostname}")
        return cleaned
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise

    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve remote hostname '{hostname}': {exc}") from exc

    if not infos:
        raise ValueError(f"Remote hostname '{hostname}' returned no DNS addresses.")

    for _family, _socktype, _proto, _canon, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if _is_forbidden_ip(ip_str):
            raise ValueError(f"Blocked private/internal resolved IP ({ip_str}) for host '{hostname}'.")

    return cleaned
