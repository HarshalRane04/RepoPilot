"""Record one-shot local CLI activity independently of worker runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_coding_sessions"
down_revision = "0017_source_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "coding_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("issue_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("issues.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("plans.id", ondelete="CASCADE")),
        sa.Column("version", sa.Integer()),
        sa.Column("client", sa.String(16), nullable=False),
        sa.Column("proposing", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("calls", postgresql.JSONB(), nullable=False),
        sa.Column("last_tool", sa.String(32)),
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("plans.id", ondelete="SET NULL")),
        sa.Column("proposal_version", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_coding_sessions_recent", "coding_sessions", ["updated_at"])
    op.create_index("ix_coding_sessions_task", "coding_sessions", ["issue_id", "updated_at"])


def downgrade() -> None:
    op.drop_table("coding_sessions")
