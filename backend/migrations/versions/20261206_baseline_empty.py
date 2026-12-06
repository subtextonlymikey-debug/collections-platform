"""baseline (empty)

Intentionally empty. It proves the migration pipeline works end to end
(alembic_version table is created) before any real table exists. Tables arrive in P2.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-06
"""

from collections.abc import Sequence

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
