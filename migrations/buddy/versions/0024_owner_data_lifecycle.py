"""Recent-first owner lists, suggestion renewal and expired text cleanup."""

from alembic import op

revision = "0024_owner_data_lifecycle"
down_revision = "0023_workflow_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _lists()
    _draft_claims()
    _suggestions()
    _retention()


def _lists() -> None:
    op.execute("""
        CREATE INDEX goals_owner_recent ON goals.goals
            (project_id, actor_id, created_at DESC, id DESC);
        CREATE INDEX inbox_project_recent ON inbox.inbound_events
            (project_id, received_at DESC, id DESC);
        CREATE INDEX intent_drafts_owner_recent ON conversation.intent_drafts
            (project_id, actor_id, created_at DESC, id DESC);
    """)


def _draft_claims() -> None:
    op.execute("""
        -- The gateway keeps no DELETE grant. It may only forget its own unresolved claim,
        -- and never one that already produced a draft or a recorded terminal failure.
        CREATE FUNCTION conversation.release_draft_claim(p_project uuid, p_actor uuid, p_draft uuid)
        RETURNS void
        LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            DELETE FROM conversation.draft_request_keys k
            WHERE k.project_id = p_project AND k.actor_id = p_actor AND k.draft_id = p_draft
              AND k.failure_code IS NULL
              AND NOT EXISTS (SELECT FROM conversation.intent_drafts d WHERE d.id = p_draft)
        $body$;
        ALTER FUNCTION conversation.release_draft_claim(uuid, uuid, uuid)
            OWNER TO buddy_conversation_owner;
        REVOKE ALL ON FUNCTION conversation.release_draft_claim(uuid, uuid, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION conversation.release_draft_claim(uuid, uuid, uuid)
            TO buddy_gateway;
    """)


def _suggestions() -> None:
    op.execute("""
        -- An undecided suggestion that expired stays as history. At most one other
        -- suggestion per message may exist, so a decided message is never summarized again.
        ALTER TABLE inbox.inbox_suggestions DROP CONSTRAINT inbox_suggestion_status;
        ALTER TABLE inbox.inbox_suggestions ADD CONSTRAINT inbox_suggestion_status
            CHECK (status IN ('SUGGESTED', 'ACCEPTED', 'DISMISSED', 'EXPIRED'));
        ALTER TABLE inbox.inbox_suggestions ADD CONSTRAINT expired_suggestion_undecided
            CHECK (status <> 'EXPIRED'
                OR (decided_by IS NULL AND decided_at IS NULL AND decision_key IS NULL));
        ALTER TABLE inbox.inbox_suggestions DROP CONSTRAINT one_suggestion_per_inbound_event;
        CREATE UNIQUE INDEX one_live_suggestion_per_inbound_event
            ON inbox.inbox_suggestions (inbox_id) WHERE status <> 'EXPIRED';
    """)


def _retention() -> None:
    op.execute("""
        DO $role$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'buddy_retention_service') THEN
                CREATE ROLE buddy_retention_service NOLOGIN;
            END IF;
            ALTER ROLE buddy_retention_service LOGIN;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_retention_service',
                current_database());
        END
        $role$;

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
                || replace(definition, 'ARRAY[', 'ARRAY[''inbox_text_expired''::text, ');
        END
        $events$;

        GRANT USAGE ON SCHEMA audit TO buddy_inbox_owner;
        GRANT INSERT (trace_id, event, result, actor_id, project_id, target_id)
            ON audit.audit_events TO buddy_inbox_owner;

        ALTER TABLE inbox.inbound_events ADD COLUMN text_redacted_at timestamptz;
        CREATE INDEX inbox_text_due ON inbox.inbound_events (retain_until, id)
            WHERE text_redacted_at IS NULL;

        -- The parent row is locked first, as in summary and decision transactions. The
        -- minute of grace outlasts any gateway transaction that began before the deadline.
        -- Identifiers, digests, versions and attachment references are kept.
        CREATE FUNCTION inbox.redact_expired_text(p_limit integer) RETURNS integer
        LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            WITH due AS MATERIALIZED (
                SELECT e.id, e.source_ref FROM inbox.inbound_events e
                WHERE e.text_redacted_at IS NULL
                  AND e.retain_until <= statement_timestamp() - interval '1 minute'
                ORDER BY e.retain_until, e.id
                LIMIT least(greatest(p_limit, 0), 500)
                FOR UPDATE SKIP LOCKED
            ), content AS (
                UPDATE inbox.inbound_content c SET content = '', sender_display = NULL
                FROM due WHERE c.source_ref = due.source_ref
            ), summaries AS (
                UPDATE inbox.inbox_suggestions s SET payload = '{}'::jsonb
                FROM due WHERE s.inbox_id = due.id
            ), redacted AS (
                UPDATE inbox.inbound_events e SET text_redacted_at = statement_timestamp()
                FROM due WHERE e.id = due.id RETURNING e.id, e.project_id
            ), audited AS (
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                SELECT gen_random_uuid(), 'inbox_text_expired', 'allowed', r.project_id, r.id
                FROM redacted r
            )
            SELECT count(*)::integer FROM redacted
        $body$;
        ALTER FUNCTION inbox.redact_expired_text(integer) OWNER TO buddy_inbox_owner;

        REVOKE ALL ON FUNCTION inbox.redact_expired_text(integer) FROM PUBLIC;
        GRANT USAGE ON SCHEMA inbox TO buddy_retention_service;
        GRANT EXECUTE ON FUNCTION inbox.redact_expired_text(integer) TO buddy_retention_service;
    """)


def downgrade() -> None:
    raise RuntimeError("Rollback preserves suggestion history and the record of erased text")
