"""Index outstanding reservations for bounded admission recovery."""

from alembic import op

revision = "0017_model_usage_pending"
down_revision = "0016_monitoring_projection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX model_usage_pending
        ON model_gateway.model_usage (created_at) WHERE result = 'pending'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX model_gateway.model_usage_pending")
