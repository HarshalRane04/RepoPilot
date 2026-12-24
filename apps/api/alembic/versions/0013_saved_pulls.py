"""Read-only pull requests are independent of the agent execution and CI ledgers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_saved_pulls"
down_revision = "0012_workspace_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_pulls",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("reviewer", sa.String(255), nullable=False),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column("access", sa.String(32), nullable=False),
        sa.Column("repository_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("repositories.id", ondelete="CASCADE")),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        *(sa.Column(name, postgresql.JSONB, nullable=False) for name in ("summary", "files", "checks", "viewed_files", "notes")),
        sa.UniqueConstraint("reviewer", "url", "access", name="uq_saved_pull_access"),
    )


def downgrade() -> None:
    op.drop_table("saved_pulls")
