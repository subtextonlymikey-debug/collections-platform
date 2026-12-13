"""Which IP address made this request? A pure function.

Behind the reverse proxy (Caddy) the TCP peer is always the proxy, so the real client address is in
``X-Forwarded-For``. That header is writable by anyone: a client can send its own. The proxy
APPENDS the address it saw to whatever the client sent, so with N trusted proxies the address we
can believe is the N-th entry counted FROM THE RIGHT; everything to its left is client-supplied and
is ignored. ``trusted_hops = 0`` means "no proxy": ignore the header completely.

If the header is missing, has fewer entries than trusted hops, or the chosen entry is not a valid
address, we use the TCP peer. We never fall back to an entry the client could have written.
"""

from __future__ import annotations

import ipaddress


def _parse(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def resolve_client_ip(peer: str | None, forwarded_for: str | None, trusted_hops: int) -> str | None:
    """The client address as text, or None when nothing valid is known."""
    peer_ip = _parse(peer)
    if trusted_hops > 0 and forwarded_for:
        entries = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if len(entries) >= trusted_hops:
            chosen = _parse(entries[-trusted_hops])
            if chosen is not None:
                return str(chosen)
    return str(peer_ip) if peer_ip is not None else None


def rate_limit_subject(ip: str | None) -> str:
    """What the rate limiter hashes. IPv6 clients usually control a whole /64, so they share one
    bucket (otherwise one machine could rotate through 2**64 addresses). Unknown -> 'unknown',
    which gives all unidentifiable clients one shared bucket (fail towards limiting)."""
    parsed = _parse(ip)
    if parsed is None:
        return "unknown"
    if isinstance(parsed, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)
