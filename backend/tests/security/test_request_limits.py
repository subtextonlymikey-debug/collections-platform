"""Body size (including streamed bodies), content type and JSON shape, at the ASGI level."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.security.cors import parse_origins
from app.security.headers import SecurityHeadersMiddleware
from app.security.request_limits import (
    RequestLimits,
    RequestLimitsMiddleware,
    UploadRule,
    json_depth,
    json_shape_problem,
    longest_list,
)

LOGO = UploadRule("PUT", "/company/logo", frozenset({"image/png", "image/jpeg"}), 300_000)
LIMITS = RequestLimits(
    max_body_bytes=1000, max_json_depth=5, max_json_list_length=10, uploads=(LOGO,)
)


async def echo_app(scope, receive, send):
    """Reads the whole body and reports what it saw."""
    received = b""
    while True:
        message = await receive()
        received += message.get("body", b"")
        if not message.get("more_body", False):
            break
    body = json.dumps({"received": len(received)}).encode()
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json")]})  # fmt: skip
    await send({"type": "http.response.body", "body": body})


def call(app, method="POST", path="/x", headers=None, chunks=(b"",), declare_length=True):
    """Run one request through ``app``; returns (status, headers dict, parsed JSON body)."""
    raw = b"".join(chunks)
    header_list = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if declare_length and raw and not any(k == b"content-length" for k, _ in header_list):
        header_list.append((b"content-length", str(len(raw)).encode()))
    scope = {"type": "http", "method": method, "path": path, "headers": header_list}
    queue = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
             for i, c in enumerate(chunks)]  # fmt: skip
    sent: list[dict] = []

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    names = [k.decode().lower() for k, _ in start["headers"]]
    assert len(names) == len(set(names)), f"duplicate response headers: {names}"
    headers_out = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    is_json = headers_out.get("content-type", "").startswith("application/json")
    return start["status"], headers_out, (json.loads(body) if body and is_json else body)


APP = RequestLimitsMiddleware(echo_app, LIMITS)
JSON_HEADERS = {"Content-Type": "application/json"}


# --- happy path ---


def test_a_normal_json_post_passes_through_unchanged():
    status, _h, body = call(APP, headers=JSON_HEADERS, chunks=(b'{"a": 1}',))
    assert (status, body) == (200, {"received": 8})


def test_content_type_parameters_are_accepted():
    status, *_ = call(APP, headers={"Content-Type": "application/json; charset=utf-8"},
                      chunks=(b"{}",))  # fmt: skip
    assert status == 200


def test_a_body_exactly_at_the_limit_passes():
    payload = b'"' + b"a" * 998 + b'"'
    assert len(payload) == 1000
    assert call(APP, headers=JSON_HEADERS, chunks=(payload,))[0] == 200


def test_requests_without_a_body_and_get_requests_are_untouched():
    assert call(APP, method="POST")[0] == 200  # e.g. a logout with no body, no content type
    assert call(APP, method="GET", headers={"Content-Type": "text/plain"})[0] == 200
    assert call(APP, method="DELETE")[0] == 200


def test_chunked_bodies_arrive_complete_at_the_application():
    status, _h, body = call(APP, headers=JSON_HEADERS, chunks=(b'{"a":', b" 1, ", b'"b": 2}'))
    assert (status, body) == (200, {"received": 16})


# --- 413: size ---


def test_a_declared_length_over_the_limit_is_refused_without_reading_it():
    status, headers, body = call(APP, headers={**JSON_HEADERS, "Content-Length": "5000"},
                                 chunks=(b"x" * 10,))  # fmt: skip
    assert status == 413
    assert body["error"]["code"] == "payload_too_large"
    assert headers["connection"] == "close"


def test_one_byte_over_the_limit_is_refused():
    assert call(APP, headers=JSON_HEADERS, chunks=(b"a" * 1001,))[0] == 413


def test_a_streamed_body_with_no_content_length_is_cut_off():
    chunks = tuple(b"a" * 400 for _ in range(10))  # 4000 bytes in pieces
    headers = {**JSON_HEADERS, "Transfer-Encoding": "chunked"}
    status, _h, body = call(APP, headers=headers, chunks=chunks, declare_length=False)
    assert status == 413
    assert body["error"]["code"] == "payload_too_large"


def test_a_lying_content_length_cannot_smuggle_a_big_body():
    headers = {**JSON_HEADERS, "Content-Length": "10"}  # claims 10, sends 4000
    chunks = tuple(b"a" * 400 for _ in range(10))
    assert call(APP, headers=headers, chunks=chunks)[0] == 413


def test_the_upload_route_gets_its_own_larger_limit():
    png = {"Content-Type": "image/png"}
    assert call(APP, method="PUT", path="/company/logo", headers=png,
                chunks=(b"a" * 250_000,))[0] == 200  # fmt: skip
    assert call(APP, method="PUT", path="/company/logo", headers=png,
                chunks=(b"a" * 300_001,))[0] == 413  # fmt: skip
    assert call(APP, headers=JSON_HEADERS, chunks=(b"a" * 5000,))[0] == 413  # others stay small


# --- 415: content type ---


@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/xml", "application/x-www-form-urlencoded",
                     "multipart/form-data; boundary=x", "image/png", ""],
)
def test_json_routes_refuse_other_content_types(content_type):
    headers = {"Content-Type": content_type} if content_type else {}
    status, _h, body = call(APP, headers=headers, chunks=(b"{}",))
    assert status == 415
    assert body["error"]["code"] == "unsupported_media_type"


def test_the_logo_route_accepts_only_images():
    assert call(APP, method="PUT", path="/company/logo",
                headers={"Content-Type": "image/jpeg"}, chunks=(b"x",))[0] == 200  # fmt: skip
    for wrong in ("application/json", "image/svg+xml", "text/plain", "image/gif"):
        assert call(APP, method="PUT", path="/company/logo",
                    headers={"Content-Type": wrong}, chunks=(b"x",))[0] == 415  # fmt: skip


def test_the_type_is_checked_before_the_size_so_a_wrong_type_never_costs_a_read():
    assert call(APP, headers={"Content-Type": "text/plain", "Content-Length": "5000"},
                chunks=(b"x",))[0] == 415  # fmt: skip


@pytest.mark.parametrize("length", ["-1", "abc", "1e3", "1, 2"])
def test_a_malformed_content_length_is_a_400(length):
    headers = {**JSON_HEADERS, "Content-Length": length}
    status, _h, body = call(APP, headers=headers, chunks=(b"{}",))
    assert status == 400
    assert body["error"]["code"] == "invalid_request"


# --- 422: JSON shape ---


def test_json_nested_too_deeply_is_refused_before_parsing():
    deep = b"[" * 6 + b"]" * 6  # depth 6 > 5
    status, _h, body = call(APP, headers=JSON_HEADERS, chunks=(deep,))
    assert (status, body["error"]["code"]) == (422, "json_too_deep")


def test_a_hostile_document_that_would_exhaust_recursion_is_refused_cheaply():
    limits = RequestLimits(max_body_bytes=2_000_000, max_json_depth=20)
    app = RequestLimitsMiddleware(echo_app, limits)
    bomb = b"[" * 200_000 + b"]" * 200_000
    assert call(app, headers=JSON_HEADERS, chunks=(bomb,))[0] == 422


def test_depth_at_the_limit_is_fine():
    assert call(APP, headers=JSON_HEADERS, chunks=(b"[" * 5 + b"]" * 5,))[0] == 200


def test_a_list_that_is_too_long_is_refused_even_when_nested():
    too_long = json.dumps({"a": {"b": list(range(11))}}).encode()
    status, _h, body = call(APP, headers=JSON_HEADERS, chunks=(too_long,))
    assert (status, body["error"]["code"]) == (422, "json_list_too_long")
    at_limit = json.dumps({"a": list(range(10))}).encode()
    assert call(APP, headers=JSON_HEADERS, chunks=(at_limit,))[0] == 200


def test_brackets_inside_strings_do_not_count_as_nesting():
    tricky = json.dumps({"text": "[[[[[[[[[[ and ]]]]] \" [[[["}).encode()
    assert call(APP, headers=JSON_HEADERS, chunks=(tricky,))[0] == 200


def test_invalid_json_is_passed_on_for_the_application_to_report():
    assert call(APP, headers=JSON_HEADERS, chunks=(b"{not json",))[0] == 200


def test_the_logo_route_is_not_json_checked():
    deep = b"[" * 50
    assert call(APP, method="PUT", path="/company/logo",
                headers={"Content-Type": "image/png"}, chunks=(deep,))[0] == 200  # fmt: skip


def test_helper_functions():
    assert json_depth(b'{"a": [1, {"b": []}]}') == 4
    assert json_depth(b'"[[["') == 0
    assert json_depth(b"") == 0
    assert longest_list({"a": [1, 2, [1, 2, 3]], "b": []}) == 3
    assert json_shape_problem(b'{"ok": [1,2]}', 5, 10) is None


# --- failure path: the client disconnects while sending ---


def test_a_disconnect_while_reading_the_body_ends_quietly():
    headers = [(b"content-type", b"application/json"), (b"content-length", b"50")]
    scope = {"type": "http", "method": "POST", "path": "/x", "headers": headers}
    sent: list = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(APP(scope, receive, send))
    assert sent == []  # no response is written to a client that is gone


def test_non_http_scopes_pass_straight_through():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(RequestLimitsMiddleware(inner, LIMITS)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


# --- security headers ---


async def plain_app(scope, receive, send):
    headers = [(b"content-type", b"text/plain")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"ok"})


async def logo_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [
        (b"content-type", b"image/png"), (b"cache-control", b"private, max-age=300"),
        (b"x-content-type-options", b"sniff-please"), (b"x-frame-options", b"ALLOWALL"),
    ]})  # fmt: skip
    await send({"type": "http.response.body", "body": b"png"})


def test_security_headers_are_added_to_every_response():
    _s, headers, _b = call(SecurityHeadersMiddleware(plain_app), method="GET")
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-frame-options"] == "DENY"
    assert headers["content-security-policy"] == "frame-ancestors 'none'"
    assert headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in headers  # HSTS belongs to the edge


def test_a_route_may_choose_its_own_cache_control_but_cannot_weaken_the_rest():
    _s, headers, _b = call(SecurityHeadersMiddleware(logo_app), method="GET")
    assert headers["cache-control"] == "private, max-age=300"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"


def test_error_responses_from_the_limits_middleware_get_the_headers_too():
    stack = SecurityHeadersMiddleware(RequestLimitsMiddleware(echo_app, LIMITS))
    status, headers, _b = call(stack, headers={"Content-Type": "text/plain"}, chunks=(b"x",))
    assert status == 415
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


# --- CORS allowlist ---


def test_cors_default_is_no_origins():
    assert parse_origins(None) == []
    assert parse_origins("") == []
    assert parse_origins("  ") == []


def test_cors_valid_origins_are_normalised_and_deduplicated():
    assert parse_origins("https://App.Acme.in, https://app.acme.in/, http://localhost:3000") == [
        "https://app.acme.in", "http://localhost:3000"
    ]


@pytest.mark.parametrize(
    "bad",
    ["*", "https://*.acme.in", "https://acme.in/path", "acme.in", "ftp://acme.in", "https://",
     "https://acme.in, *", "null", "https://acme.in:99999999", "javascript:alert(1)"],
)
def test_cors_wildcards_paths_and_junk_are_refused(bad):
    with pytest.raises(ValueError):
        parse_origins(bad)
