"""Keep the source report separate from the text sent to a planning model."""

import sqlalchemy as sa
from alembic import op

revision = "0016_task_references"
down_revision = "0015_regression_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("issues", sa.Column("reference_url", sa.String(1024), nullable=True))
    op.create_index("ix_issues_reference_url", "issues", ["reference_url"])


def downgrade() -> None:
    op.drop_index("ix_issues_reference_url", table_name="issues")
    op.drop_column("issues", "reference_url")
