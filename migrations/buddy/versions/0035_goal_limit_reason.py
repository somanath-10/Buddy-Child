"""A goal that reaches its time limit records its own audit event, not an owner cancel.

Records kept, roll forward: once a ``goal_limit_reached`` audit row exists, the older event
list cannot be restored without deleting audit records, so the downgrade is refused.
"""

from alembic import op

revision = "0035_goal_limit_reason"
down_revision = "0034_retained_evidence_reads"
branch_labels = None
depends_on = None

_EVENTS = (
    "'goal_state_changed','goal_plan_validated','goal_replanned_fixture',"
    "'goal_finalization_unconfirmed','goal_limit_reached'"
)


def upgrade() -> None:
    op.execute("""
        -- Extend whichever event list is current instead of restating it here.
        DO $events$
        DECLARE definition text;
        BEGIN
            SELECT pg_get_constraintdef(oid) INTO STRICT definition FROM pg_constraint
            WHERE conrelid = 'audit.audit_events'::regclass AND conname = 'audit_event_kind';
            IF position('ARRAY[' IN definition) = 0 THEN
                RAISE EXCEPTION 'unexpected audit event constraint';
            END IF;
            ALTER TABLE audit.audit_events DROP CONSTRAINT audit_event_kind;
            EXECUTE 'ALTER TABLE audit.audit_events ADD CONSTRAINT audit_event_kind '
                || replace(definition, 'ARRAY[', 'ARRAY[''goal_limit_reached''::text, ');
        END
        $events$;
    """)
    # The owner console lists the new event beside the goal's state changes. Same
    # signature, owner and grants as 0015; only the event list changes.
    op.execute(f"""
        DROP INDEX audit.owner_console_audit_goal_events;
        CREATE INDEX owner_console_audit_goal_events
            ON audit.audit_events(project_id,target_id,occurred_at DESC,id DESC)
            WHERE event IN ({_EVENTS});

        CREATE OR REPLACE FUNCTION audit.owner_goal_page(
            p_project uuid,p_actor uuid,p_after uuid,p_limit int)
        RETURNS TABLE(id uuid,goal_id uuid,event text,result text,occurred_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $body$
            WITH scoped AS (
                SELECT a.id,g.id AS goal_id,a.event,a.result,a.occurred_at
                FROM audit.audit_events a
                JOIN goals.goals g ON (g.project_id,g.id)=(a.project_id,a.target_id)
                WHERE (g.project_id,g.actor_id)=(p_project,p_actor)
                    AND (a.actor_id IS NULL OR a.actor_id=p_actor)
                    AND identity.active_owner(p_actor,p_project)
                    AND a.event IN ({_EVENTS})
                    AND p_limit BETWEEN 1 AND 101
            ), cursor_row AS (SELECT s.id,s.occurred_at FROM scoped s WHERE s.id=p_after)
            SELECT s.id,s.goal_id,s.event,s.result,s.occurred_at
            FROM scoped s
            WHERE p_after IS NULL OR EXISTS (
                SELECT FROM cursor_row c WHERE (s.occurred_at,s.id)<(c.occurred_at,c.id)
            )
            ORDER BY s.occurred_at DESC,s.id DESC LIMIT least(greatest(p_limit,0),101)
        $body$;
    """)


def downgrade() -> None:
    raise RuntimeError("Preserve goal_limit_reached audit records; roll forward")
