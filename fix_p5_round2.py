"""P5 CI round 2: run from the repository root. Safe to run twice."""
import pathlib

def edit(path, pairs):
    p = pathlib.Path(path)
    text = p.read_text()
    for old, new in pairs:
        if new in text:  # checked first: some replacements contain the old text
            print("already  ", path, "->", old.strip()[:50])
        elif old in text:
            text = text.replace(old, new, 1)
            print("fixed    ", path, "->", old.strip()[:50])
        else:
            print("NOT FOUND", path, "->", old.strip()[:50])
    p.write_text(text)

# 1. GET /audit router: keep the keyword the team's tests use (engine=), add engine_for=
edit("backend/app/security/audit_routes.py", [
    ("    engine_for: Callable[[Request], Engine | None] | Engine | None = None,\n) -> APIRouter:",
     "    engine: Engine | None = None,\n    *,\n    engine_for: Callable[[Request], Engine | None] | None = None,\n) -> APIRouter:"),
    ("``engine_for`` is the engine itself (tests), or a function of the request that returns it\n    (the app passes P3's, so tests that inject an engine into ``create_app`` work).",
     "``engine`` is used as is (tests); ``engine_for`` is a function of the request that returns\n    it (the app passes P3's, so an engine injected into ``create_app`` is the one used)."),
    ("        engine = engine_for(request) if callable(engine_for) else engine_for\n        with tenant_session(identity.tenant_id, engine=engine) as session:",
     "        used = engine_for(request) if engine_for else engine\n        with tenant_session(identity.tenant_id, engine=used) as session:"),
])

# 2. Logo upload: P4's route checks the real bytes and answers 422 for anything that is not a
#    PNG/JPEG, whatever the declared type. P5 only caps the size there.
edit("backend/app/security/request_limits.py", [
    ("    content_types: frozenset[str]\n",
     "    content_types: frozenset[str] | None  # None: any type (the route checks the bytes)\n"),
    ("        if content_type not in allowed_types:",
     "        if allowed_types is not None and content_type not in allowed_types:"),
])
edit("backend/app/security/install.py", [
    ('UploadRule("PUT", LOGO_PATH, LOGO_TYPES, settings.max_logo_request_bytes)',
     'UploadRule("PUT", LOGO_PATH, None, settings.max_logo_request_bytes)'),
    ('LOGO_TYPES = frozenset({"image/png", "image/jpeg"})\n', ""),
])

# 3. The oversized-payload test: one huge string is CUT at 2,000 characters by redaction (fine);
#    the marker is for a payload that is big as a whole.
edit("backend/tests/db/test_db_audit.py", [
    ('    huge = {"text": "x" * (MAX_PAYLOAD_BYTES + 10)}\n    marker = prepare_payload(huge)',
     '    huge = {str(n): "x" * 1000 for n in range(MAX_PAYLOAD_BYTES // 1000 + 10)}\n    marker = prepare_payload(huge)'),
    ('def test_the_input_objects_are_not_modified(',
     'def test_one_huge_string_is_cut_not_stored_whole():\n    cut = prepare_payload({"text": "x" * (MAX_PAYLOAD_BYTES + 10)})\n    assert len(cut["text"]) < 2100 and cut["text"].endswith("[truncated]")\n\n\ndef test_the_input_objects_are_not_modified('),
])

# 4. .env.example must list every setting (tests/test_config.py)
env = pathlib.Path(".env.example")
if not env.exists():
    raise SystemExit("NOT FOUND .env.example: run this from the repository root")
text = env.read_text()
block = """
# --- Request protection (P5) ---
RATE_LIMIT_LOGIN_PER_MINUTE=20
RATE_LIMIT_USER_PER_MINUTE=300
RATE_LIMIT_API_KEY_PER_MINUTE=600
# Reverse proxies trusted to append the client address to X-Forwarded-For (1 = Caddy, 0 = none)
TRUSTED_PROXY_HOPS=1
MAX_REQUEST_BODY_BYTES=1048576
MAX_LOGO_REQUEST_BYTES=270000
MAX_JSON_DEPTH=20
MAX_JSON_LIST_LENGTH=1000
# Comma-separated exact origins, for example https://app.example.com. Empty = CORS off.
CORS_ALLOWED_ORIGINS=
"""
if "RATE_LIMIT_LOGIN_PER_MINUTE" in text:
    print("already   .env.example")
else:
    env.write_text(text.rstrip("\n") + "\n" + block)
    print("fixed     .env.example (9 settings added)")
