"""Disable diagnostics independently without changing operational authority."""

from alembic import op

revision = "0013_shadow_kill_switch"
down_revision = "0012_shadow_observation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $role$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_shadow_operator') THEN
                CREATE ROLE buddy_shadow_operator NOLOGIN;
            END IF;
        END $role$;

        ALTER TABLE shadow.queue_limits ADD COLUMN enabled boolean NOT NULL DEFAULT true;
        GRANT USAGE ON SCHEMA shadow TO buddy_shadow_operator;
        GRANT SELECT (singleton,enabled),UPDATE (enabled) ON shadow.queue_limits
            TO buddy_shadow_operator;

        -- No old public data path can bypass the new check.
        ALTER FUNCTION shadow.submit_context(uuid,text,timestamptz,text[])
            RENAME TO submit_when_enabled;
        ALTER FUNCTION shadow.claim_context() RENAME TO claim_when_enabled;
        ALTER FUNCTION shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)
            RENAME TO complete_when_enabled;
        REVOKE ALL ON FUNCTION shadow.submit_when_enabled(uuid,text,timestamptz,text[])
            FROM PUBLIC,buddy_shadow_submitter;
        REVOKE ALL ON FUNCTION shadow.claim_when_enabled(),
            shadow.complete_when_enabled(text,uuid,text,jsonb,integer,timestamptz)
            FROM PUBLIC,buddy_shadow_observer;

        CREATE FUNCTION shadow.observer_enabled() RETURNS boolean
        LANGUAGE plpgsql SET search_path=pg_catalog AS $enabled$
        DECLARE active boolean;
        BEGIN
            -- Synchronize with the operator's UPDATE, without waiting on it or
            -- holding the lock across an advice request.
            SELECT q.enabled INTO active FROM shadow.queue_limits q
                WHERE q.singleton FOR SHARE NOWAIT;
            RETURN coalesce(active,false);
        EXCEPTION WHEN lock_not_available THEN
            RETURN false;
        END $enabled$;

        CREATE FUNCTION shadow.submit_context(p_selection uuid,p_context text,p_as_of timestamptz,
            p_allowed text[]) RETURNS boolean
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $submit$
            SELECT CASE WHEN shadow.observer_enabled() THEN
                shadow.submit_when_enabled(p_selection,p_context,p_as_of,p_allowed)
                ELSE false END
        $submit$;

        CREATE FUNCTION shadow.claim_context()
        RETURNS TABLE(context_id text,fence uuid,request jsonb)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $claim$
        BEGIN
            IF shadow.observer_enabled() THEN
                RETURN QUERY SELECT c.context_id,c.fence,c.request FROM shadow.claim_when_enabled() c;
            END IF;
        END $claim$;

        CREATE FUNCTION shadow.complete_context(p_context text,p_fence uuid,p_status text,
            p_observation jsonb,p_latency integer,p_snapshot_available_at timestamptz) RETURNS boolean
        LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $complete$
            SELECT CASE WHEN shadow.observer_enabled() THEN
                shadow.complete_when_enabled(p_context,p_fence,p_status,p_observation,p_latency,
                    p_snapshot_available_at)
                ELSE false END
        $complete$;

        ALTER FUNCTION shadow.observer_enabled() OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.submit_context(uuid,text,timestamptz,text[]) OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.claim_context() OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)
            OWNER TO buddy_shadow_owner;
        REVOKE ALL ON FUNCTION shadow.observer_enabled(),
            shadow.submit_context(uuid,text,timestamptz,text[]),shadow.claim_context(),
            shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION shadow.submit_context(uuid,text,timestamptz,text[])
            TO buddy_shadow_submitter;
        GRANT EXECUTE ON FUNCTION shadow.claim_context(),
            shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz) TO buddy_shadow_observer;
    """)


def downgrade() -> None:
    raise RuntimeError("P11 rollback keeps the independent observer kill switch and audit records")
