"""Foundation role grants and workflow bridge outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY[
                'buddy_gateway', 'buddy_workflow_bridge_owner', 'buddy_workflow_bridge',
                'buddy_executor', 'buddy_runtime', 'buddy_sandbox', 'buddy_learner'
            ] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_gateway LOGIN;
            EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
            EXECUTE format(
                'GRANT CONNECT ON DATABASE %I TO buddy_gateway, buddy_workflow_bridge',
                current_database()
            );
        END
        $roles$
    """)
    op.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    op.execute("CREATE SCHEMA workflow_bridge AUTHORIZATION buddy_workflow_bridge_owner")
    op.create_table(
        "command_outbox",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("subject_ref", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("kind IN ('workflow.start', 'workflow.signal')", name="outbox_kind"),
        schema="workflow_bridge",
    )
    op.execute("ALTER TABLE workflow_bridge.command_outbox OWNER TO buddy_workflow_bridge_owner")
    op.execute("REVOKE ALL ON SCHEMA workflow_bridge FROM PUBLIC")
    op.execute("REVOKE ALL ON TABLE workflow_bridge.command_outbox FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA workflow_bridge TO buddy_workflow_bridge")
    op.execute("GRANT SELECT, INSERT ON workflow_bridge.command_outbox TO buddy_workflow_bridge")


def downgrade() -> None:
    raise RuntimeError("P00 rollback preserves the outbox and its migration history")
