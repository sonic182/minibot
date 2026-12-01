from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}
_DNS_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# Headers that pick the destination behind a shared edge or change message framing: letting the model set them on
# a credentialed request would route the bound token elsewhere or smuggle a request on the pooled connection.
_RESERVED_HEADERS = frozenset(
    {
        "host",
        "forwarded",
        "x-host",
        "x-original-host",
        "x-original-url",
        "x-rewrite-url",
        "transfer-encoding",
        "content-length",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
    }
)
_RESERVED_HEADER_PREFIXES = ("x-forwarded-", "proxy-")


def http_origin(url: str) -> str | None:
    """Return ``scheme://host[:port]`` of an http(s) URL, lowercased and without a default port."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def is_valid_host(host: str) -> bool:
    if _ip(host) is not None:
        return True
    labels = host.split(".")
    return len(host) <= 253 and all(_DNS_LABEL.fullmatch(label) for label in labels)


def is_loopback_host(host: str) -> bool:
    address = _ip(host)
    return host == "localhost" if address is None else address.is_loopback


def is_header_name(name: str) -> bool:
    return _HEADER_NAME.fullmatch(name) is not None


def is_reserved_header(name: str) -> bool:
    lowered = name.lower()
    return lowered in _RESERVED_HEADERS or lowered.startswith(_RESERVED_HEADER_PREFIXES)


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None
