"""Keep optional source comparisons separate from immutable patch validation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_check_comparisons"
down_revision = "0013_saved_pulls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "check_comparisons",
        sa.Column("validation_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("validation_results.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("evidence_hash", sa.String(128), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("artifact_records.id", ondelete="SET NULL")),
    )


def downgrade() -> None:
    op.drop_table("check_comparisons")
