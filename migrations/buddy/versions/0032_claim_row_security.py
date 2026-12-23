"""Row security on the draft request keys (0019) and plan generation claims (0021).

Both tables were created without row-level security. They now carry the same role
policies as their sibling tables. The SECURITY DEFINER functions that delete claims run
as the table owner, which row security does not restrict.
"""

from alembic import op

revision = "0032_claim_row_security"
down_revision = "0030_workflow_review_reasons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        -- Only the gateway holds grants; mirror the gateway policy on goal records.
        ALTER TABLE conversation.draft_request_keys ENABLE ROW LEVEL SECURITY;
        CREATE POLICY gateway_access ON conversation.draft_request_keys
            TO buddy_gateway USING (true);

        -- Only the workflow worker holds grants; mirror managed_records on plan revisions.
        ALTER TABLE plans.generation_claims ENABLE ROW LEVEL SECURITY;
        CREATE POLICY managed_records ON plans.generation_claims
            TO buddy_workflow_worker USING (goals.managed_workflow(goal_id));
    """)


def downgrade() -> None:
    # Policies only; no records are touched.
    op.execute("""
        DROP POLICY managed_records ON plans.generation_claims;
        ALTER TABLE plans.generation_claims DISABLE ROW LEVEL SECURITY;
        DROP POLICY gateway_access ON conversation.draft_request_keys;
        ALTER TABLE conversation.draft_request_keys DISABLE ROW LEVEL SECURITY;
    """)
