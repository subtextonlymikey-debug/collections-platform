"""Tests for scripts/check_migrations.py (the backward-compatibility rule for migrations)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_migrations.py"
spec = importlib.util.spec_from_file_location("check_migrations", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def violations_for(tmp_path: Path, upgrade_body: str, downgrade_body: str = "pass") -> list[str]:
    source = (
        "import sqlalchemy as sa\nfrom alembic import op\n\n"
        f"def upgrade() -> None:\n{_indent(upgrade_body)}\n\n"
        f"def downgrade() -> None:\n{_indent(downgrade_body)}\n"
    )
    path = tmp_path / "0002_test.py"
    path.write_text(source, encoding="utf-8")
    return checker.check_file(path)


def _indent(body: str) -> str:
    return "\n".join("    " + line for line in body.splitlines())


def test_real_migrations_pass():
    assert checker.check_directory(checker.DEFAULT_DIR) == []


def test_empty_upgrade_passes(tmp_path):
    assert violations_for(tmp_path, "pass") == []


@pytest.mark.parametrize(
    "statement",
    [
        'op.drop_column("users", "legacy")',
        'op.drop_table("old")',
        'op.drop_constraint("uq_x", "users")',
        'op.rename_table("a", "b")',
        'op.alter_column("users", "name", new_column_name="full_name")',
        'op.alter_column("users", "age", type_=sa.BigInteger())',
        'op.alter_column("users", "email", nullable=False)',
        'op.add_column("users", sa.Column("plan", sa.String(), nullable=False))',
        'op.execute("ALTER TABLE users DROP COLUMN legacy")',
        'op.execute("alter table users alter column age type bigint")',
        'op.execute("ALTER TABLE users ALTER COLUMN a SET NOT NULL")',
    ],
)
def test_breaking_operations_are_flagged(tmp_path, statement):
    found = violations_for(tmp_path, statement)
    assert len(found) == 1, found
    assert "0002_test.py:" in found[0]


@pytest.mark.parametrize(
    "statement",
    [
        'op.create_table("things", sa.Column("id", sa.Integer(), primary_key=True))',
        'op.add_column("users", sa.Column("nickname", sa.String(), nullable=True))',
        'op.add_column("users", sa.Column("plan", sa.String()))',
        (
            'op.add_column("users", '
            'sa.Column("plan", sa.String(), nullable=False, server_default="free"))'
        ),
        'op.create_index("ix_users_email", "users", ["email"])',
        'op.alter_column("users", "email", nullable=True)',
        'op.execute("UPDATE users SET plan = \'free\'")',
    ],
)
def test_additive_operations_pass(tmp_path, statement):
    assert violations_for(tmp_path, statement) == []


def test_downgrade_may_drop_things(tmp_path):
    body = 'op.add_column("users", sa.Column("nickname", sa.String(), nullable=True))'
    assert violations_for(tmp_path, body, 'op.drop_column("users", "nickname")') == []


def test_allow_comment_with_reason_on_line_above(tmp_path):
    body = '# backward-compat: unused since release 2026-12-20\nop.drop_column("users", "legacy")'
    assert violations_for(tmp_path, body) == []


def test_allow_comment_with_reason_on_same_line(tmp_path):
    body = 'op.drop_table("old")  # backward-compat: table unused since the previous release'
    assert violations_for(tmp_path, body) == []


def test_allow_comment_without_reason_is_rejected(tmp_path):
    body = '# backward-compat:\nop.drop_column("users", "legacy")'
    assert len(violations_for(tmp_path, body)) == 1


def test_comment_far_away_does_not_count(tmp_path):
    body = '# backward-compat: some reason\nx = 1\ny = 2\nop.drop_column("users", "legacy")'
    assert len(violations_for(tmp_path, body)) == 1


def test_main_exit_codes(tmp_path, capsys):
    assert checker.main(["check", str(tmp_path)]) == 0
    (tmp_path / "0002_bad.py").write_text(
        "from alembic import op\n\ndef upgrade():\n    op.drop_table('t')\n", encoding="utf-8"
    )
    assert checker.main(["check", str(tmp_path)]) == 1
    assert "not backward compatible" in capsys.readouterr().err
    assert checker.main(["check", str(tmp_path / "missing")]) == 2
