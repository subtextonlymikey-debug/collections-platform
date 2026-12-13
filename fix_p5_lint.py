import pathlib

root = pathlib.Path("backend/app/security")
edits = {
    "audit.py": [
        ("from datetime import datetime\n", ""),
        ("query: AuditQuery):  # noqa: ANN201", "query: AuditQuery):"),
    ],
    "install.py": [
        ("    assert isinstance(error, SecurityError)\n",
         "    if not isinstance(error, SecurityError):\n        raise error\n"),
        ("    assert isinstance(error, RequestValidationError)\n",
         "    if not isinstance(error, RequestValidationError):\n        raise error\n"),
    ],
    "isolation.py": [("(engine) -> IsolationReport:  # noqa: ANN001 - SQLAlchemy Engine",
                      "(engine) -> IsolationReport:")],
    "ratelimit.py": [
        ("(self, engine) -> None:  # noqa: ANN001 - SQLAlchemy Engine", "(self, engine) -> None:"),
        ("application_name: str):  # noqa: ANN201", "application_name: str):"),
    ],
    "redaction.py": [
        ("(bytes, bytearray, memoryview)", "bytes | bytearray | memoryview"),
        ("(list, tuple, set, frozenset)", "list | tuple | set | frozenset"),
    ],
}
for name, pairs in edits.items():
    path = root / name
    text = path.read_text()
    for old, new in pairs:
        if old in text:
            text = text.replace(old, new)
            print("fixed    ", name, "->", old[:45].strip())
        elif new in text:
            print("already  ", name, "->", old[:45].strip())
        else:
            print("NOT FOUND", name, "->", old[:45].strip())
    path.write_text(text)
