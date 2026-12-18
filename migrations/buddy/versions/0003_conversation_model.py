"""Add scoped conversation, atomic inbox decisions and model usage."""

from alembic import op

revision = "0003_conversation_model"
down_revision = "0002_access_inbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE namespace text;
        BEGIN
            FOREACH namespace IN ARRAY ARRAY['conversation', 'model_gateway'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'buddy_' || namespace || '_owner') THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', 'buddy_' || namespace || '_owner');
                END IF;
                EXECUTE format('CREATE SCHEMA %I AUTHORIZATION %I', namespace, 'buddy_' || namespace || '_owner');
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO buddy_gateway', namespace);
            END LOOP;
        END
        $roles$;

        ALTER TABLE inbox.inbound_events ADD CONSTRAINT inbox_source_binding
            UNIQUE (id, project_id, source_ref, source_digest);
        ALTER TABLE inbox.inbox_suggestions RENAME COLUMN source_summary_version TO source_version;
        ALTER TABLE inbox.inbox_suggestions DROP CONSTRAINT inbox_suggestions_status_check;
        ALTER TABLE inbox.inbox_suggestions ADD CONSTRAINT inbox_suggestion_status
            CHECK (status IN ('SUGGESTED', 'ACCEPTED', 'DISMISSED'));

        ALTER TABLE inbox.inbox_suggestions
            ADD COLUMN source_digest char(64),
            ADD COLUMN payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload) = 'object'),
            ADD COLUMN expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days'),
            ADD COLUMN decided_by uuid REFERENCES identity.identities(id),
            ADD COLUMN decided_at timestamptz,
            ADD COLUMN decision_key varchar(128),
            ADD COLUMN decision_version integer CHECK (decision_version >= 1),
            ADD COLUMN draft_id uuid,
            ADD CONSTRAINT one_suggestion_per_inbound_event UNIQUE (inbox_id),
            ADD CONSTRAINT inbox_suggestion_project UNIQUE (id, project_id);

        UPDATE inbox.inbox_suggestions s SET source_digest = e.source_digest
        FROM inbox.inbound_events e
        WHERE (e.id, e.project_id, e.source_ref) = (s.inbox_id, s.project_id, s.source_ref);
        ALTER TABLE inbox.inbox_suggestions
            ALTER COLUMN source_digest SET NOT NULL,
            ADD CONSTRAINT suggestion_bound_source
            FOREIGN KEY (inbox_id, project_id, source_ref, source_digest)
                REFERENCES inbox.inbound_events(id, project_id, source_ref, source_digest),
            ADD CONSTRAINT inbox_suggestion_scope_source UNIQUE (id, project_id, source_ref),
            ADD CONSTRAINT inbox_suggestion_draft_state CHECK ((status = 'ACCEPTED') = (draft_id IS NOT NULL));
        GRANT SELECT, INSERT ON inbox.inbox_suggestions TO buddy_gateway;
        GRANT UPDATE (status, version, decided_by, decided_at, decision_key, decision_version, draft_id)
            ON inbox.inbox_suggestions TO buddy_gateway;

        GRANT USAGE ON SCHEMA identity TO buddy_inbox_owner;
        GRANT SELECT (id, active) ON identity.identities, identity.projects TO buddy_inbox_owner;
        GRANT SELECT (actor_id, project_id, active, role) ON identity.memberships TO buddy_inbox_owner;
        CREATE FUNCTION inbox.read_inbound_body(p_actor uuid, p_project uuid, p_inbox uuid)
        RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            SELECT c.content FROM inbox.inbound_events e
            JOIN inbox.inbound_content c ON c.source_ref = e.source_ref
            JOIN identity.memberships m ON m.project_id = e.project_id AND m.actor_id = p_actor
            JOIN identity.identities a ON a.id = m.actor_id
            JOIN identity.projects p ON p.id = e.project_id
            WHERE e.id = p_inbox AND e.project_id = p_project AND e.retain_until > now()
              AND e.status <> 'DISMISSED' AND a.active AND p.active AND m.active AND m.role = 'owner'
        $body$;
        ALTER FUNCTION inbox.read_inbound_body(uuid, uuid, uuid) OWNER TO buddy_inbox_owner;
        REVOKE ALL ON FUNCTION inbox.read_inbound_body(uuid, uuid, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION inbox.read_inbound_body(uuid, uuid, uuid) TO buddy_gateway;

        ALTER TABLE audit.audit_events DROP CONSTRAINT audit_events_event_check;
        ALTER TABLE audit.audit_events ADD CONSTRAINT audit_event_kind CHECK (
            event IN ('identity_denied', 'inbound_received', 'inbound_rejected', 'inbound_conflict',
                'inbox_reviewed', 'inbox_dismissed', 'review_denied', 'suggestion_created',
                'suggestion_accepted', 'suggestion_dismissed', 'conversation_created',
                'intent_draft_created', 'intent_draft_edited')
        );

        CREATE TABLE conversation.conversations (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (id, project_id, actor_id)
        );
        CREATE TABLE conversation.messages (
            id uuid PRIMARY KEY,
            conversation_id uuid NOT NULL,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            owner_words text NOT NULL CHECK (length(owner_words) BETWEEN 1 AND 16384),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (id, project_id, actor_id),
            FOREIGN KEY (conversation_id, project_id, actor_id)
                REFERENCES conversation.conversations(id, project_id, actor_id)
        );
        CREATE TABLE conversation.intent_drafts (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            owner_message_id uuid,
            source_suggestion_id uuid UNIQUE,
            source_ref uuid,
            intent text NOT NULL CHECK (intent IN ('review_repository', 'explain', 'clarify')),
            target text,
            criteria jsonb NOT NULL,
            constraints jsonb NOT NULL,
            ambiguities jsonb NOT NULL,
            confidence double precision CHECK (confidence BETWEEN 0 AND 1),
            version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
            status text NOT NULL CHECK (status IN ('DRAFT', 'CLARIFY')),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (id, project_id, source_suggestion_id),
            CHECK ((source_suggestion_id IS NULL) = (source_ref IS NULL)),
            FOREIGN KEY (owner_message_id, project_id, actor_id)
                REFERENCES conversation.messages(id, project_id, actor_id),
            FOREIGN KEY (source_suggestion_id, project_id, source_ref)
                REFERENCES inbox.inbox_suggestions(id, project_id, source_ref)
        );
        ALTER TABLE inbox.inbox_suggestions ADD CONSTRAINT suggestion_accepts_only_own_draft
            FOREIGN KEY (draft_id, project_id, id)
                REFERENCES conversation.intent_drafts(id, project_id, source_suggestion_id);

        CREATE TABLE model_gateway.model_usage (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            scope_id uuid NOT NULL,
            purpose text NOT NULL,
            role text NOT NULL,
            agent_id text NOT NULL,
            agent_version text NOT NULL,
            profile_id text NOT NULL,
            currency text NOT NULL,
            reserved_minor integer NOT NULL CHECK (reserved_minor >= 0),
            settled_minor integer CHECK (settled_minor BETWEEN 0 AND reserved_minor),
            input_tokens integer CHECK (input_tokens >= 0),
            output_tokens integer CHECK (output_tokens >= 0),
            elapsed_ms integer CHECK (elapsed_ms >= 0),
            result text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX model_usage_scope ON model_gateway.model_usage (project_id, scope_id);
        ALTER TABLE conversation.conversations OWNER TO buddy_conversation_owner;
        ALTER TABLE conversation.messages OWNER TO buddy_conversation_owner;
        ALTER TABLE conversation.intent_drafts OWNER TO buddy_conversation_owner;
        ALTER TABLE model_gateway.model_usage OWNER TO buddy_model_gateway_owner;
        GRANT SELECT, INSERT ON conversation.conversations, conversation.messages,
            conversation.intent_drafts, model_gateway.model_usage TO buddy_gateway;
        GRANT UPDATE (intent, target, criteria, constraints, ambiguities, confidence, version, status)
            ON conversation.intent_drafts TO buddy_gateway;
        GRANT UPDATE (settled_minor, input_tokens, output_tokens, elapsed_ms, result)
            ON model_gateway.model_usage TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError("P02 rollback preserves conversation, inbox decisions, and usage history")
