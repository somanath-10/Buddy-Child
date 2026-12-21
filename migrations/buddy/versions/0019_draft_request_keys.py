"""Bind owner draft retries before any model work starts."""

from alembic import op

revision = "0019_draft_request_keys"
down_revision = "0018_notifier_receipt_priority"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE conversation.draft_request_keys (
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            key_digest char(64) NOT NULL,
            request_digest char(64) NOT NULL,
            draft_id uuid NOT NULL UNIQUE,
            failure_code varchar(64) CHECK (failure_code ~ '^MODEL_[A-Z_]+$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, actor_id, key_digest)
        );
        ALTER TABLE conversation.draft_request_keys OWNER TO buddy_conversation_owner;
        GRANT SELECT, INSERT (project_id, actor_id, key_digest, request_digest, draft_id),
            UPDATE (failure_code) ON conversation.draft_request_keys TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Preserve draft request claims during rollback to avoid duplicate model work"
    )
