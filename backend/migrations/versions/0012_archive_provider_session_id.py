"""Add provider conversation id to archived sessions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "archived_sessions",
        sa.Column("provider_session_id", sa.String(length=36), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("archived_sessions", "provider_session_id")
