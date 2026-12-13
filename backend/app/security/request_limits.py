"""Request size, content type and JSON shape limits, as a pure ASGI middleware.

For every POST / PUT / PATCH that has a body:
* 415 unless the content type is allowed (``application/json`` by default; the logo route allows
  PNG and JPEG instead);
* 413 when the body is larger than the limit. This is enforced on the declared Content-Length AND
  while reading, so a streamed (chunked) body with no Content-Length is cut off too;
* for JSON bodies, 422 when the nesting is deeper, or a list longer, than the configured limits
  (checked before the application parses anything, so a hostile document cannot exhaust memory or
  recursion).

The body is buffered (at most the limit, 1 MiB by default) and handed on unchanged.
LIMIT: this guards the body, not the number of requests (that is the rate limiter) and not the
total time a client may take to send it (that is the server's job).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.security.errors import error_body

BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
JSON_TYPES = frozenset({"application/json"})

Scope = dict
Message = dict
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


@dataclass(frozen=True)
class UploadRule:
    """A route that takes a file instead of JSON."""

    method: str
    path: str
    content_types: frozenset[str] | None  # None: any type (the route checks the bytes)
    max_bytes: int


@dataclass(frozen=True)
class RequestLimits:
    max_body_bytes: int = 1_048_576
    max_json_depth: int = 20
    max_json_list_length: int = 1000
    uploads: tuple[UploadRule, ...] = ()


def json_depth(raw: bytes) -> int:
    """Deepest nesting of [] and {} in ``raw``, found with a single pass that understands strings
    (so brackets inside text do not count). Works on invalid JSON too, and uses no recursion."""
    depth = deepest = 0
    in_string = escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # closing quote
                in_string = False
            continue
        if byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            deepest = max(deepest, depth)
        elif byte in (0x5D, 0x7D):  # ] }
            depth = max(0, depth - 1)
    return deepest


def longest_list(value: object) -> int:
    """Length of the longest list anywhere in a parsed JSON document (iterative)."""
    longest = 0
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, list):
            longest = max(longest, len(current))
            stack.extend(current)
        elif isinstance(current, dict):
            stack.extend(current.values())
    return longest


def json_shape_problem(raw: bytes, max_depth: int, max_list: int) -> tuple[str, str] | None:
    """(code, message) when the document is too deep or has too long a list, else None.
    Invalid JSON returns None: the application reports that as its normal 422."""
    if json_depth(raw) > max_depth:
        return "json_too_deep", "The JSON document is nested too deeply."
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if longest_list(parsed) > max_list:
        return "json_list_too_long", "The JSON document contains a list that is too long."
    return None


def _header_values(scope: Scope, name: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name]


async def _send_error(
    send: Send, status: int, code: str, message: str, *, close: bool = False
) -> None:
    body = json.dumps(error_body(code, message)).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if close:
        headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class RequestLimitsMiddleware:
    def __init__(self, app: Callable, limits: RequestLimits) -> None:
        self.app = app
        self.limits = limits

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in BODY_METHODS:
            await self.app(scope, receive, send)
            return

        rule = next(
            (
                r
                for r in self.limits.uploads
                if r.method == scope["method"] and r.path == scope["path"]
            ),
            None,
        )
        max_bytes = rule.max_bytes if rule else self.limits.max_body_bytes
        allowed_types = rule.content_types if rule else JSON_TYPES

        lengths = _header_values(scope, b"content-length")
        declared: int | None = None
        if len(lengths) > 1 or (lengths and not lengths[0].strip().isdigit()):
            await _send_error(send, 400, "invalid_request", "The Content-Length header is invalid.")
            return
        if lengths:
            declared = int(lengths[0])
        has_body = bool(declared) or bool(_header_values(scope, b"transfer-encoding"))
        if not has_body:
            await self.app(scope, receive, send)
            return

        content_types = _header_values(scope, b"content-type")
        content_type = content_types[0].split(";")[0].strip().lower() if content_types else ""
        if allowed_types is not None and content_type not in allowed_types:
            await _send_error(
                send, 415, "unsupported_media_type", "The content type is not supported here."
            )
            return
        if declared is not None and declared > max_bytes:
            await _send_error(send, 413, "payload_too_large", "The request body is too large.",
                              close=True)  # fmt: skip
            return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            piece = message.get("body", b"")
            total += len(piece)
            if total > max_bytes:  # also catches a lying or missing Content-Length
                await _send_error(send, 413, "payload_too_large", "The request body is too large.",
                                  close=True)  # fmt: skip
                return
            chunks.append(piece)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        if rule is None:
            problem = json_shape_problem(
                body, self.limits.max_json_depth, self.limits.max_json_list_length
            )
            if problem:
                await _send_error(send, 422, problem[0], problem[1])
                return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # later calls see the client's disconnect

        await self.app(scope, replay, send)
