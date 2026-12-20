"""Allow a separate, opt-in run of the proposed tests on the original implementation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_regression_checks"
down_revision = "0014_check_comparisons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("check_comparisons", sa.Column("mode", sa.String(16), nullable=False, server_default="original"))
    op.add_column("check_comparisons", sa.Column("test_paths", postgresql.JSONB, nullable=False, server_default="[]"))
    op.drop_constraint("check_comparisons_pkey", "check_comparisons", type_="primary")
    op.create_primary_key("check_comparisons_pkey", "check_comparisons", ["validation_id", "mode"])


def downgrade() -> None:
    op.execute("DELETE FROM check_comparisons WHERE mode <> 'original'")
    op.drop_constraint("check_comparisons_pkey", "check_comparisons", type_="primary")
    op.create_primary_key("check_comparisons_pkey", "check_comparisons", ["validation_id"])
    op.drop_column("check_comparisons", "test_paths")
    op.drop_column("check_comparisons", "mode")
