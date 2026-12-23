"""Record why an exact workflow run was quarantined, and review runs Temporal no longer has."""

from alembic import op

revision = "0030_workflow_review_reasons"
down_revision = "0028_notification_read_audit"
branch_labels = None
depends_on = None

_CLOSED = "'UNCONFIRMED','FAILED','TIMED_OUT','CANCELED','TERMINATED'"
# NOT_FOUND: the relay repeatedly found no record of the exact delivered run, for
# example after a retention purge or a lost Temporal store. It can never finalize.
_REASONS = f"{_CLOSED},'NOT_FOUND'"
# Longer than any run can live: the 73-hour goal limit plus the finalization retries.
# A missing run younger than this is more likely a misconfigured namespace than a purge.
_NOT_FOUND_AFTER = "96 hours"


def _install_review_function(*, record_reason: bool) -> None:
    reasons = _REASONS if record_reason else _CLOSED
    missing = (
        f"""
                    AND (p_reason <> 'NOT_FOUND'
                         OR d.delivered_at < clock_timestamp() - interval '{_NOT_FOUND_AFTER}')"""
        if record_reason
        else ""
    )
    # Kept in a Goals-owned row correlated by trace ID, so the shared audit event
    # vocabulary and the owner timeline readers stay unchanged.
    reason_row = (
        """
            INSERT INTO goals.review_reasons (goal_id, run_id, reason, trace_id)
            VALUES (p_goal, p_run, p_reason, trace);"""
        if record_reason
        else ""
    )
    # CREATE OR REPLACE keeps the existing owner and execution grants intact.
    # The body is 0023's, plus the reason row and the NOT_FOUND age check.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION workflow_bridge.require_review(
            p_goal uuid, p_run text, p_command uuid, p_reason text
        ) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $review$
        DECLARE
            scope_id uuid;
            closed uuid;
            trace uuid := gen_random_uuid();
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
                    AND d.signal_kind IS NULL AND d.run_id = p_run AND d.delivered_at IS NOT NULL{missing}
              )
            RETURNING g.project_id INTO scope_id;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
            VALUES (trace, 'goal_finalization_unconfirmed', 'quarantined', scope_id, p_goal);{reason_row}
            -- The supervisor is gone, so nothing else will ever close these.
            FOR closed IN SELECT tasks.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'task_state_changed', 'quarantined', scope_id, closed);
            END LOOP;
            FOR closed IN SELECT owner_decisions.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'question_cancelled', 'allowed', scope_id, closed);
            END LOOP;
            FOR closed IN SELECT policy.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'action_invalidated', 'denied', scope_id, closed);
            END LOOP;
            RETURN true;
        END
        $review$;
    """)


def upgrade() -> None:
    # Kept across a rollback as review evidence, hence IF NOT EXISTS. Only the
    # require_review port (owned by buddy_goals_owner) writes it; no runtime grants.
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS goals.review_reasons (
            goal_id uuid PRIMARY KEY REFERENCES goals.goals(id),
            run_id text NOT NULL,
            reason text NOT NULL CHECK (reason IN ({_REASONS})),
            trace_id uuid NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        ALTER TABLE goals.review_reasons OWNER TO buddy_goals_owner;
        REVOKE ALL ON goals.review_reasons FROM PUBLIC;
    """)
    _install_review_function(record_reason=True)


def downgrade() -> None:
    # Restore 0023's policy. Quarantined goals and recorded reasons are evidence and stay.
    _install_review_function(record_reason=False)
