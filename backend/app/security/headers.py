"""Response security headers, as a pure ASGI middleware.

Always set (a route cannot weaken them): X-Content-Type-Options: nosniff, Referrer-Policy:
no-referrer, X-Frame-Options: DENY, Content-Security-Policy: frame-ancestors 'none'.
Set only when the route did not choose its own: Cache-Control: no-store (the logo route overrides).

NOT set here: Strict-Transport-Security. HSTS belongs to the edge (Caddy) that terminates TLS; it
is a deployment step documented in docs/security.md. The Caddyfile is deliberately untouched.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

FORCED = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
)
DEFAULTS = ((b"cache-control", b"no-store"),)


class SecurityHeadersMiddleware:
    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                forced = {name for name, _ in FORCED}
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in forced]
                present = {k.lower() for k, _ in headers}
                headers.extend(FORCED)
                headers.extend(item for item in DEFAULTS if item[0] not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
