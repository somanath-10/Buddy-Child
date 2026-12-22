"""Owner-authorized release of a stuck target, and on-request erasure of test conversations."""

from alembic import op

revision = "0026_owner_release_erase"
down_revision = "0025_learning_failures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _audit_events()
    _authorizations()
    _ledger()
    _monitoring()
    _erasure()


def _audit_events() -> None:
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
                || replace(definition, 'ARRAY[', 'ARRAY[''target_release_authorized''::text, '
                    '''target_released''::text, ''conversation_text_erased''::text, ');
        END
        $events$;
    """)


def _authorizations() -> None:
    op.execute("""
        CREATE FUNCTION goals.has_ended(p_goal uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $ended$
            SELECT EXISTS (SELECT FROM goals.goals WHERE id=p_goal AND status IN
                ('COMPLETED','CANCELLED','PARTIAL','FAILED','REQUIRES_REVIEW'))
        $ended$;
        ALTER FUNCTION goals.has_ended(uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.has_ended(uuid) FROM PUBLIC;
        GRANT USAGE ON SCHEMA goals TO buddy_policy_owner;
        GRANT EXECUTE ON FUNCTION goals.has_ended(uuid)
            TO buddy_policy_owner,buddy_executor_service;

        -- A separate owner decision, never an approval: it cannot authorize a send.
        CREATE TABLE policy.target_releases (
            id uuid PRIMARY KEY,
            action_id uuid NOT NULL,
            action_hash text NOT NULL,
            actor_id uuid NOT NULL,
            project_id uuid NOT NULL,
            policy_version integer NOT NULL,
            attempt_no integer NOT NULL CHECK (attempt_no BETWEEN 1 AND 3),
            request_hash text NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
            idempotency_hash text NOT NULL CHECK (idempotency_hash ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '1 hour',
            UNIQUE (action_id,idempotency_hash),
            UNIQUE (id,action_id,action_hash,attempt_no),
            FOREIGN KEY (action_id,action_hash,actor_id,project_id,policy_version)
                REFERENCES policy.action_proposals(id,action_hash,actor_id,project_id,policy_version)
        );
        ALTER TABLE policy.target_releases OWNER TO buddy_policy_owner;
        REVOKE ALL ON policy.target_releases FROM PUBLIC;
        GRANT SELECT ON policy.target_releases TO buddy_executor_service;
    """)


def _ledger() -> None:
    op.execute("""
        -- The outcome stays MANUAL_REVIEW: a release frees the target, it proves nothing.
        ALTER TABLE executor.action_ledger ADD COLUMN released_by uuid,
            ADD FOREIGN KEY (released_by,action_id,action_hash,attempt_no)
                REFERENCES policy.target_releases(id,action_id,action_hash,attempt_no),
            ADD CHECK (released_by IS NULL OR state='MANUAL_REVIEW');
        -- held_key is derived, so rebuilding it loses nothing.
        ALTER TABLE executor.action_ledger DROP COLUMN held_key;
        ALTER TABLE executor.action_ledger
            ADD COLUMN held_key text GENERATED ALWAYS AS (
                CASE WHEN state NOT IN ('SUCCEEDED','FAILED_DEFINITE') AND released_by IS NULL
                    THEN resource_key END
            ) STORED,
            ADD FOREIGN KEY (action_id,held_key,fence)
                REFERENCES executor.resource_claims(action_id,resource_key,fence)
                DEFERRABLE INITIALLY DEFERRED;
        GRANT UPDATE (released_by) ON executor.action_ledger TO buddy_executor_service;
        GRANT SELECT (released_by) ON executor.action_ledger
            TO buddy_policy_owner,buddy_monitor_owner;

        DO $edges$
        DECLARE
            definition text := pg_get_functiondef('executor.validate_transition()'::regprocedure);
            quarantined CONSTANT text := 'OR (OLD.state = ''MANUAL_REVIEW'' AND NOT NEW.retryable';
        BEGIN
            IF position(quarantined IN definition) = 0 THEN
                RAISE EXCEPTION 'unexpected ledger guard';
            END IF;
            EXECUTE replace(definition,quarantined,$clause$OR (OLD.state = 'MANUAL_REVIEW'
                            AND NEW.state = 'MANUAL_REVIEW'
                            AND OLD.released_by IS NULL AND NEW.released_by IS NOT NULL
                            AND (to_jsonb(OLD) - ARRAY['updated_at','released_by','held_key'])
                                = (to_jsonb(NEW) - ARRAY['updated_at','released_by','held_key']))
                        OR (OLD.state = 'MANUAL_REVIEW' AND OLD.released_by IS NULL
                            AND NOT NEW.retryable$clause$);
        END $edges$;

        CREATE FUNCTION executor.guard_release() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $guard$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM policy.target_releases r
                JOIN policy.action_proposals p ON p.id=r.action_id AND p.action_hash=r.action_hash
                JOIN identity.memberships m
                    ON (m.actor_id,m.project_id)=(r.actor_id,r.project_id)
                JOIN identity.identities i ON i.id=r.actor_id
                JOIN identity.projects s ON s.id=r.project_id
                WHERE r.id=NEW.released_by AND r.action_id=NEW.action_id
                    AND r.action_hash=NEW.action_hash AND r.attempt_no=NEW.attempt_no
                    AND r.expires_at>clock_timestamp() AND goals.has_ended(p.goal_id)
                    AND m.active AND m.role='owner' AND i.active AND s.active
            ) THEN
                RAISE check_violation USING MESSAGE='RELEASE_NOT_AUTHORIZED';
            END IF;
            RETURN NEW;
        END $guard$;
        ALTER FUNCTION executor.guard_release() OWNER TO buddy_executor_owner;
        REVOKE ALL ON FUNCTION executor.guard_release() FROM PUBLIC;
        CREATE TRIGGER guard_release BEFORE UPDATE OF released_by ON executor.action_ledger
            FOR EACH ROW EXECUTE FUNCTION executor.guard_release();

        CREATE FUNCTION policy.release_status(p_project uuid,p_actor uuid,p_action uuid)
        RETURNS TABLE(action_id uuid,action_hash text,state text,attempt_no integer,
            available_at timestamptz,expires_at timestamptz)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $status$
            SELECT r.action_id,r.action_hash,CASE
                    WHEN l.released_by IS NOT NULL THEN 'RELEASED'
                    WHEN r.state<>'MANUAL_REVIEW' OR NOT goals.has_ended(p.goal_id)
                        THEN 'UNAVAILABLE'
                    WHEN live.expires_at IS NOT NULL THEN 'AUTHORIZED'
                    WHEN l.updated_at+interval '1 hour'>clock_timestamp() THEN 'WAITING'
                    ELSE 'AVAILABLE' END,
                r.attempt_no,
                CASE WHEN r.state='MANUAL_REVIEW' AND l.released_by IS NULL
                    THEN l.updated_at+interval '1 hour' END,
                live.expires_at
            FROM executor.owner_receipt(p_project,p_actor,p_action) r
            JOIN policy.action_proposals p ON p.id=r.action_id
            LEFT JOIN executor.action_ledger l ON l.action_id=r.action_id
            LEFT JOIN LATERAL (
                SELECT max(t.expires_at) AS expires_at FROM policy.target_releases t
                WHERE t.action_id=r.action_id AND t.attempt_no=r.attempt_no
                    AND t.expires_at>clock_timestamp()
            ) live ON true
        $status$;

        CREATE FUNCTION policy.authorize_release(p_id uuid,p_project uuid,p_actor uuid,
            p_action uuid,p_hash text,p_attempt integer,p_key text,p_request text) RETURNS text
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $authorize$
        DECLARE
            prior policy.target_releases%ROWTYPE;
            current_state text;
        BEGIN
            PERFORM 1 FROM policy.action_proposals p WHERE p.id=p_action AND p.action_hash=p_hash
                AND p.actor_id=p_actor AND p.project_id=p_project FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN 'NOT_FOUND'; END IF;
            SELECT s.state INTO current_state
                FROM policy.release_status(p_project,p_actor,p_action) s
                WHERE s.action_hash=p_hash AND s.attempt_no=p_attempt;
            SELECT * INTO prior FROM policy.target_releases r
                WHERE r.action_id=p_action AND r.idempotency_hash=p_key;
            IF FOUND THEN
                RETURN CASE WHEN prior.id=p_id AND prior.request_hash=p_request
                    AND current_state IN ('AUTHORIZED','RELEASED') THEN current_state
                    ELSE 'CONFLICT' END;
            END IF;
            IF current_state IS DISTINCT FROM 'AVAILABLE'
                OR EXISTS (SELECT FROM policy.approvals a WHERE a.id=p_id)
                OR EXISTS (SELECT FROM policy.target_releases r WHERE r.id=p_id)
            THEN RETURN 'CONFLICT'; END IF;
            INSERT INTO policy.target_releases(id,action_id,action_hash,actor_id,project_id,
                policy_version,attempt_no,request_hash,idempotency_hash)
            SELECT p_id,p.id,p.action_hash,p.actor_id,p.project_id,p.policy_version,p_attempt,
                p_request,p_key FROM policy.action_proposals p WHERE p.id=p_action;
            RETURN 'AUTHORIZED';
        END $authorize$;
        ALTER FUNCTION policy.release_status(uuid,uuid,uuid) OWNER TO buddy_policy_owner;
        ALTER FUNCTION policy.authorize_release(uuid,uuid,uuid,uuid,text,integer,text,text)
            OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.release_status(uuid,uuid,uuid),
            policy.authorize_release(uuid,uuid,uuid,uuid,text,integer,text,text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.release_status(uuid,uuid,uuid),
            policy.authorize_release(uuid,uuid,uuid,uuid,text,integer,text,text)
            TO buddy_gateway;
    """)


def _monitoring() -> None:
    op.execute("""
        DO $fleet$
        DECLARE
            definition text := pg_get_functiondef('observability.fleet()'::regprocedure);
            open CONSTANT text := 'l.state IN (''UNKNOWN'',''RECONCILING'',''MANUAL_REVIEW'')';
        BEGIN
            IF position(open IN definition) = 0 THEN RAISE EXCEPTION 'unexpected fleet view'; END IF;
            EXECUTE replace(definition,open,open||' AND l.released_by IS NULL');
        END $fleet$;
    """)


def _erasure() -> None:
    op.execute("""
        ALTER TABLE conversation.messages ADD COLUMN text_erased_at timestamptz;
        ALTER TABLE conversation.intent_drafts ADD COLUMN text_erased_at timestamptz;
        GRANT USAGE ON SCHEMA audit TO buddy_conversation_owner;
        GRANT INSERT (trace_id,event,result,actor_id,project_id,target_id)
            ON audit.audit_events TO buddy_conversation_owner;

        -- On request only. No schedule or age calls this. A draft that became a goal is kept,
        -- because the goal is bound to its exact content.
        CREATE FUNCTION conversation.erasable_text() RETURNS TABLE(messages bigint,drafts bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $count$
            SELECT (SELECT count(*) FROM conversation.messages WHERE text_erased_at IS NULL),
                (SELECT count(*) FROM conversation.intent_drafts
                    WHERE text_erased_at IS NULL AND status<>'COMMITTED')
        $count$;

        CREATE FUNCTION conversation.erase_messages(p_limit integer) RETURNS integer
        LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $messages$
            WITH due AS MATERIALIZED (
                SELECT id FROM conversation.messages WHERE text_erased_at IS NULL
                ORDER BY created_at,id LIMIT least(greatest(p_limit,0),500) FOR UPDATE SKIP LOCKED
            ), erased AS (
                UPDATE conversation.messages m
                SET owner_words='[erased]',text_erased_at=statement_timestamp()
                FROM due WHERE m.id=due.id RETURNING m.id,m.project_id
            ), audited AS (
                INSERT INTO audit.audit_events(trace_id,event,result,project_id,target_id)
                SELECT gen_random_uuid(),'conversation_text_erased','allowed',project_id,id
                FROM erased
            )
            SELECT count(*)::integer FROM erased
        $messages$;

        CREATE FUNCTION conversation.erase_drafts(p_limit integer) RETURNS integer
        LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $drafts$
            WITH due AS MATERIALIZED (
                SELECT id FROM conversation.intent_drafts
                WHERE text_erased_at IS NULL AND status<>'COMMITTED'
                ORDER BY created_at,id LIMIT least(greatest(p_limit,0),500) FOR UPDATE SKIP LOCKED
            ), erased AS (
                -- The new version refuses any commit that was reviewed before the erasure.
                UPDATE conversation.intent_drafts d SET intent='clarify',target=NULL,
                    criteria='[]'::jsonb,ambiguities='[]'::jsonb,confidence=NULL,status='CLARIFY',
                    version=d.version+1,text_erased_at=statement_timestamp()
                FROM due WHERE d.id=due.id RETURNING d.id,d.project_id
            ), audited AS (
                INSERT INTO audit.audit_events(trace_id,event,result,project_id,target_id)
                SELECT gen_random_uuid(),'conversation_text_erased','allowed',project_id,id
                FROM erased
            )
            SELECT count(*)::integer FROM erased
        $drafts$;
        ALTER FUNCTION conversation.erasable_text() OWNER TO buddy_conversation_owner;
        ALTER FUNCTION conversation.erase_messages(integer) OWNER TO buddy_conversation_owner;
        ALTER FUNCTION conversation.erase_drafts(integer) OWNER TO buddy_conversation_owner;
        REVOKE ALL ON FUNCTION conversation.erasable_text(),conversation.erase_messages(integer),
            conversation.erase_drafts(integer) FROM PUBLIC;
        GRANT USAGE ON SCHEMA conversation TO buddy_retention_service;
        GRANT EXECUTE ON FUNCTION conversation.erasable_text(),
            conversation.erase_messages(integer),conversation.erase_drafts(integer)
            TO buddy_retention_service;
    """)


def downgrade() -> None:
    raise RuntimeError("Preserve release decisions and the record of erased text; roll forward")
