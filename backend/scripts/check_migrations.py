"""CI check: every migration must be backward compatible with the PREVIOUS release.

Rollbacks do not undo migrations, so during a rollback the old code runs against the new
schema. That only works if a migration never removes or changes something the old code still
uses ("add first, remove in a later release").

Looks only at ``upgrade()`` and flags operations that break the previous release:

  * dropping a column, table or constraint, renaming a table or column, changing a column type
  * making an existing column NOT NULL
  * adding a NOT NULL column without a ``server_default`` (old code cannot insert rows)
  * raw SQL (``op.execute``) containing DROP / RENAME / ALTER ... TYPE / SET NOT NULL

A flagged operation is allowed only with a comment on the same line or the line above:

    # backward-compat: column unused since release 2026-12-20 (removed from code in <PR link>)

The reason is mandatory. The PR checklist asks the author to confirm it.

Usage: python scripts/check_migrations.py [versions_dir]    (exit code 1 when violations exist)
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "migrations" / "versions"

ALWAYS_UNSAFE = {
    "drop_column": "drops a column the previous release may still read or write",
    "drop_table": "drops a table the previous release may still use",
    "drop_constraint": "drops a constraint; check the previous release does not rely on it",
    "rename_table": "renames a table the previous release still uses",
}
RAW_SQL_UNSAFE = re.compile(
    r"\b("
    r"drop\s+(column|table|constraint)"
    r"|rename\s+(to|column)"
    r"|set\s+not\s+null"
    r"|alter\s+column\s+\S+\s+(set\s+data\s+)?type"
    r")\b",
    re.IGNORECASE,
)
ALLOW_COMMENT = re.compile(r"#\s*backward-compat:\s*\S+")
MIGRATION_OBJECTS = {"op", "batch_op"}


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _problem_for(call: ast.Call, method: str) -> str | None:
    if method in ALWAYS_UNSAFE:
        return ALWAYS_UNSAFE[method]
    if method == "alter_column":
        if _keyword(call, "new_column_name") is not None:
            return "renames a column the previous release still uses"
        if _keyword(call, "type_") is not None:
            return "changes a column type; the previous release may not handle the new type"
        if _is_false(_keyword(call, "nullable")):
            return "makes an existing column NOT NULL; the previous release may write NULL"
    if method == "add_column":
        for column in ast.walk(call):
            if (
                isinstance(column, ast.Call)
                and isinstance(column.func, ast.Attribute)
                and column.func.attr == "Column"
                and _is_false(_keyword(column, "nullable"))
                and _keyword(column, "server_default") is None
            ):
                return (
                    "adds a NOT NULL column without server_default; "
                    "the previous release cannot insert rows"
                )
    if method == "execute":
        for part in ast.walk(call):
            if (
                isinstance(part, ast.Constant)
                and isinstance(part.value, str)
                and RAW_SQL_UNSAFE.search(part.value)
            ):
                return "raw SQL that removes or changes schema the previous release uses"
    return None


def _is_allowed(lines: list[str], call: ast.Call) -> bool:
    first = max(call.lineno - 1, 1)  # the line above the statement counts too
    last = call.end_lineno or call.lineno
    return any(ALLOW_COMMENT.search(lines[n - 1]) for n in range(first, last + 1))


def check_file(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))
    violations: list[str] = []
    for function in ast.walk(tree):
        if not (isinstance(function, ast.FunctionDef) and function.name == "upgrade"):
            continue
        for call in ast.walk(function):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id in MIGRATION_OBJECTS
            ):
                continue
            problem = _problem_for(call, call.func.attr)
            if problem and not _is_allowed(lines, call):
                violations.append(
                    f"{path.name}:{call.lineno}: op.{call.func.attr}() {problem}. "
                    "Split it over two releases, or add '# backward-compat: <reason>'."
                )
    return violations


def check_directory(directory: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(directory.glob("*.py")):
        violations.extend(check_file(path))
    return violations


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else DEFAULT_DIR
    if not directory.is_dir():
        print(f"Migrations folder not found: {directory}", file=sys.stderr)
        return 2
    violations = check_directory(directory)
    for line in violations:
        print(f"::error::{line}")
    if violations:
        print(f"{len(violations)} migration(s) are not backward compatible.", file=sys.stderr)
        return 1
    print("Migration backward-compatibility check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
