"""Persist sessions until explicit closure or dismissal."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recoverable_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("session_id", sa.String(10), nullable=False, index=True),
        sa.Column("incarnation", sa.String(64), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("directory", sa.String(4096), nullable=False),
        sa.Column("profile", sa.String(32), nullable=False),
        sa.Column("provider_session_id", sa.String(36), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("alive", sa.Boolean(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("recoverable_sessions")
