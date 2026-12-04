"""Outbound-URL guard (SSRF) - ONE shared check for every place the platform
POSTs to a URL that a tenant or an API-key holder typed in.

Extracted from the omnichannel consumer-webhook guard (``webhook_service``),
which now delegates here, so the events relay and omnichannel share one rule:
HTTPS only, and never a loopback / private / link-local / reserved host -
whether written as a literal, a numeric/hex IP, or a hostname that RESOLVES to
one (e.g. an A record pointing at 169.254.169.254).

``strict_dns`` also rejects a host that cannot be resolved. Saving a URL stays
lenient (a DNS blip must not reject a good URL, and offline CI cannot resolve);
callers re-check with ``strict_dns=False`` immediately before EVERY send, which
is the authoritative guard against DNS re-pointing.
"""
import ipaddress
import socket
from urllib.parse import urlparse


class OutboundUrlError(ValueError):
    """The URL may not be sent to. The message is user-safe."""


def is_blocked_ip(ip: "ipaddress._BaseAddress") -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_outbound_url(url: str, *, strict_dns: bool = False, label: str = "URL") -> str:
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise OutboundUrlError(f"{label} must use https://.")
    host = parsed.hostname
    if not host:
        raise OutboundUrlError(f"{label} is missing a host.")
    lowered = host.lower()
    if lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local"):
        raise OutboundUrlError(f"{label} cannot target localhost.")

    try:
        ip = ipaddress.ip_address(host)
        if is_blocked_ip(ip):
            raise OutboundUrlError(f"{label} cannot target a private or reserved IP.")
        return url
    except ValueError as exc:
        if isinstance(exc, OutboundUrlError):
            raise

    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        if strict_dns:
            raise OutboundUrlError(f"Could not resolve the {label.lower()} host.")
        return url
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if is_blocked_ip(addr):
            raise OutboundUrlError(f"{label} resolves to a private or reserved IP.")
    return url
