"""Index eligible goals for the existing per-project admission check."""

from alembic import op

revision = "0020_active_goal_admission"
down_revision = "0019_draft_request_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX goal_outstanding_by_project ON goals.goals (project_id)
        WHERE status NOT IN ('COMPLETED','FAILED','PARTIAL','CANCELLED','REQUIRES_REVIEW')
    """)


def downgrade() -> None:
    op.execute("DROP INDEX goals.goal_outstanding_by_project")
