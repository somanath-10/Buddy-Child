"""Allow exact externally closed workflow runs to be quarantined for review."""

from alembic import op

revision = "0022_external_workflow_closure"
down_revision = "0021_plan_generation_claims"
branch_labels = None
depends_on = None


def _install_review_function(*, external_closure: bool) -> None:
    reasons = "'UNCONFIRMED', 'FAILED', 'TIMED_OUT'"
    if external_closure:
        reasons += ", 'CANCELED', 'TERMINATED'"
    # CREATE OR REPLACE keeps the existing owner and execution grants intact.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION workflow_bridge.require_review(
            p_goal uuid, p_run text, p_command uuid, p_reason text
        ) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $review$
        DECLARE
            scope_id uuid;
        BEGIN
            -- The relay has inspected the exact pinned Temporal run. This is
            -- a one-way transition; no task or workflow can be restarted here.
            IF p_reason IS NULL OR p_reason NOT IN ({reasons}) THEN
                RETURN false;
            END IF;
            UPDATE goals.goals g SET status = 'REQUIRES_REVIEW', version = g.version + 1
            WHERE g.id = p_goal
              AND g.status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'PARTIAL', 'REQUIRES_REVIEW')
              AND EXISTS (
                  SELECT 1 FROM workflow_bridge.deliveries d
                  WHERE d.goal_id = p_goal AND d.command_id = p_command
                    AND d.signal_kind IS NULL AND d.run_id = p_run AND d.delivered_at IS NOT NULL
              )
            RETURNING g.project_id INTO scope_id;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
            VALUES (gen_random_uuid(), 'goal_finalization_unconfirmed', 'quarantined', scope_id, p_goal);
            RETURN true;
        END
        $review$;
    """)


def upgrade() -> None:
    _install_review_function(external_closure=True)


def downgrade() -> None:
    # Revert the policy, not previously quarantined records or audit evidence.
    _install_review_function(external_closure=False)
