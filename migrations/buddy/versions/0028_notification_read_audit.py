"""Audit an owner's first read of a notification.

The read stamp is written inside notifier.owner_read, so the audit row is too: only
the call that sets read_at records it, and older gateway code needs no change.
"""

from alembic import op

revision = "0028_notification_read_audit"
down_revision = "0027_erased_draft_edits"
branch_labels = None
depends_on = None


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
                || replace(definition, 'ARRAY[', 'ARRAY[''notification_read''::text, ');
        END
        $events$;

        GRANT USAGE ON SCHEMA audit TO buddy_notifier_owner;
        GRANT INSERT (trace_id, event, result, actor_id, project_id, target_id)
            ON audit.audit_events TO buddy_notifier_owner;

        -- Same signature, owner and grants; adds the audit row to the first read only.
        CREATE OR REPLACE FUNCTION notifier.owner_read(p_project uuid,p_actor uuid,p_id uuid)
        RETURNS jsonb
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $read$
        DECLARE r notifier.requests%ROWTYPE;
        BEGIN
            IF NOT identity.active_owner(p_actor,p_project) THEN RETURN NULL; END IF;
            SELECT * INTO r FROM notifier.requests WHERE
                (notification_id,project_id,actor_id)=(p_id,p_project,p_actor) FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF r.read_at IS NULL THEN
                UPDATE notifier.requests SET read_at=clock_timestamp() WHERE notification_id=p_id
                    RETURNING * INTO r;
                UPDATE notifier.deliveries SET state='READ',updated_at=r.read_at
                    WHERE notification_id=p_id AND channel='in_app' AND state='SENT';
                INSERT INTO audit.audit_events
                    (trace_id, event, result, actor_id, project_id, target_id)
                VALUES (gen_random_uuid(), 'notification_read', 'allowed',
                    p_actor, p_project, p_id);
            END IF;
            RETURN notifier.owner_projection(r);
        END $read$;
    """)


def downgrade() -> None:
    raise RuntimeError("Preserve the record of notification reads; roll forward")
