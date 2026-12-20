"""Keep review progress per patch, run and reviewer."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_workspace_reviews"
down_revision = "0011_artifact_tombstones"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_agent_steps_run_name_time", "agent_steps", ["run_id", "step_name", "created_at", "id"]),
    ("ix_issues_created_id", "issues", ["created_at", "id"]),
    ("ix_agent_runs_started_id", "agent_runs", ["started_at", "id"]),
)


def upgrade() -> None:
    op.create_table(
        "patch_reviews",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("patch_hash", sa.String(64), nullable=False),
        sa.Column("reviewer", sa.String(255), nullable=False),
        sa.Column("viewed_files", postgresql.JSONB, nullable=False),
        sa.Column("notes", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("run_id", "patch_hash", "reviewer", name="uq_patch_review_reviewer"),
    )
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
    op.drop_table("patch_reviews")
