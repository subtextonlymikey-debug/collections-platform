"""P5 CI round 3: run from the repository root. Safe to run twice."""
import pathlib

def edit(path, pairs):
    p = pathlib.Path(path)
    text = p.read_text()
    for old, new in pairs:
        if new in text:
            print("already  ", path, "->", old.strip()[:50])
        elif old in text:
            text = text.replace(old, new, 1)
            print("fixed    ", path, "->", old.strip()[:50])
        else:
            print("NOT FOUND", path, "->", old.strip()[:50])
    p.write_text(text)

edit("backend/app/main.py", [
    ('        create_audit_router(require("audit:read"), lambda request: request.app.state.auth.engine)\n',
     '        create_audit_router(\n'
     '            require("audit:read"), engine_for=lambda request: request.app.state.auth.engine\n'
     '        )\n'),
])
edit("backend/app/security/audit_routes.py", [
    ("from fastapi import APIRouter, Depends, Request\n",
     "from fastapi import APIRouter, Depends, Request, Response\n"),
    ("        request: Request, identity: Identity = Depends(identity_dependency)\n    ) -> dict[str, Any]:\n        try:",
     "        request: Request,\n        response: Response,\n        identity: Identity = Depends(identity_dependency),\n    ) -> dict[str, Any]:\n"
     "        response.headers[\"Cache-Control\"] = \"no-store\"  # an audit trail is never cached\n        try:"),
])
