"""Add identity, scoped inbox, and append-only audit records."""

from alembic import op

revision = "0002_access_inbox"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE namespace text;
        BEGIN
            FOREACH namespace IN ARRAY ARRAY['identity', 'inbox', 'audit'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'buddy_' || namespace || '_owner') THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', 'buddy_' || namespace || '_owner');
                END IF;
                EXECUTE format('CREATE SCHEMA %I AUTHORIZATION %I', namespace, 'buddy_' || namespace || '_owner');
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO buddy_gateway', namespace);
            END LOOP;
        END
        $roles$;
        CREATE TABLE identity.identities (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            issuer varchar(200) NOT NULL,
            subject varchar(200) NOT NULL,
            active boolean NOT NULL DEFAULT true,
            UNIQUE (issuer, subject)
        );
        CREATE TABLE identity.projects (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            scope_key varchar(100) NOT NULL UNIQUE,
            name varchar(100) NOT NULL,
            active boolean NOT NULL DEFAULT true
        );
        CREATE TABLE identity.memberships (
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            role text NOT NULL CHECK (role IN ('owner', 'viewer')),
            active boolean NOT NULL DEFAULT true,
            PRIMARY KEY (actor_id, project_id)
        );
        CREATE TABLE inbox.inbound_events (
            id uuid PRIMARY KEY,
            provider varchar(100) NOT NULL,
            channel text NOT NULL CHECK (channel IN ('webhook', 'email', 'messaging')),
            source_account varchar(100) NOT NULL,
            external_event_id varchar(100) NOT NULL,
            source_revision integer NOT NULL CHECK (source_revision BETWEEN 1 AND 10000),
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            source_digest char(64) NOT NULL CHECK (source_digest ~ '^[0-9a-f]{64}$'),
            source_ref uuid NOT NULL UNIQUE,
            attachment_count integer NOT NULL CHECK (attachment_count BETWEEN 0 AND 10),
            status text NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW', 'SUMMARIZED', 'DISMISSED')),
            version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
            received_at timestamptz NOT NULL DEFAULT now(),
            retain_until timestamptz NOT NULL DEFAULT (now() + interval '30 days'),
            UNIQUE (provider, channel, source_account, external_event_id, source_revision),
            UNIQUE (id, project_id)
        );
        CREATE INDEX inbox_project_page ON inbox.inbound_events (project_id, id);
        CREATE TABLE inbox.inbound_content (
            source_ref uuid PRIMARY KEY REFERENCES inbox.inbound_events(source_ref),
            content text NOT NULL CHECK (length(content) <= 16384),
            sender_display varchar(200),
            attachments jsonb NOT NULL CHECK (jsonb_typeof(attachments) = 'array')
        );
        CREATE TABLE inbox.quarantined_receipts (
            inbox_id uuid NOT NULL REFERENCES inbox.inbound_events(id),
            observed_digest char(64) NOT NULL CHECK (observed_digest ~ '^[0-9a-f]{64}$'),
            observed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (inbox_id, observed_digest)
        );
        CREATE TABLE inbox.reviews (
            inbox_id uuid NOT NULL,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            decision text NOT NULL CHECK (decision IN ('review', 'dismiss')),
            input_version integer NOT NULL CHECK (input_version >= 1),
            result_status text NOT NULL CHECK (result_status IN ('NEW', 'SUMMARIZED', 'DISMISSED')),
            reviewed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (inbox_id, decision),
            FOREIGN KEY (inbox_id, project_id) REFERENCES inbox.inbound_events(id, project_id)
        );
        CREATE TABLE inbox.inbox_suggestions (
            id uuid PRIMARY KEY,
            inbox_id uuid NOT NULL,
            project_id uuid NOT NULL,
            source_summary_version integer NOT NULL CHECK (source_summary_version >= 1),
            intent text NOT NULL CHECK (intent IN ('review_repository', 'explain', 'clarify')),
            source_ref uuid NOT NULL REFERENCES inbox.inbound_events(source_ref),
            status text NOT NULL CHECK (status IN ('SUGGESTED', 'DISMISSED')),
            version integer NOT NULL CHECK (version >= 1),
            UNIQUE (inbox_id, source_summary_version),
            FOREIGN KEY (inbox_id, project_id) REFERENCES inbox.inbound_events(id, project_id)
        );
        CREATE TABLE audit.audit_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            trace_id uuid NOT NULL,
            actor_id uuid,
            project_id uuid,
            target_id uuid,
            event text NOT NULL CHECK (
                event IN ('identity_denied','inbound_received','inbound_rejected',
                          'inbound_conflict','inbox_reviewed','inbox_dismissed','review_denied')
            ),
            result text NOT NULL CHECK (result IN ('allowed', 'denied', 'quarantined')),
            occurred_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE identity.identities OWNER TO buddy_identity_owner;
        ALTER TABLE identity.projects OWNER TO buddy_identity_owner;
        ALTER TABLE identity.memberships OWNER TO buddy_identity_owner;
        ALTER TABLE inbox.inbound_events OWNER TO buddy_inbox_owner;
        ALTER TABLE inbox.inbound_content OWNER TO buddy_inbox_owner;
        ALTER TABLE inbox.quarantined_receipts OWNER TO buddy_inbox_owner;
        ALTER TABLE inbox.reviews OWNER TO buddy_inbox_owner;
        ALTER TABLE inbox.inbox_suggestions OWNER TO buddy_inbox_owner;
        ALTER TABLE audit.audit_events OWNER TO buddy_audit_owner;
        GRANT SELECT ON ALL TABLES IN SCHEMA identity TO buddy_gateway;
        GRANT SELECT, INSERT ON inbox.inbound_events, inbox.reviews TO buddy_gateway;
        GRANT UPDATE (status, version) ON inbox.inbound_events TO buddy_gateway;
        GRANT INSERT ON inbox.inbound_content, inbox.quarantined_receipts, audit.audit_events TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError("P01 rollback preserves inbox content and audit history")
