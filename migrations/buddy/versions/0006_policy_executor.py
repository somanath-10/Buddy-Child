"""Pin exact protected proposals, decisions, dispatches and fake effects separately."""

from alembic import op

revision = "0006_policy_executor"
down_revision = "0005_temporal_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY[
                'buddy_policy_owner', 'buddy_executor_owner', 'buddy_fake_provider_owner',
                'buddy_executor_service', 'buddy_fake_provider'
            ] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_executor_service LOGIN;
            ALTER ROLE buddy_fake_provider LOGIN;
            EXECUTE format(
                'GRANT CONNECT ON DATABASE %I TO buddy_executor_service, buddy_fake_provider',
                current_database()
            );
        END
        $roles$;

        CREATE SCHEMA policy AUTHORIZATION buddy_policy_owner;
        CREATE SCHEMA executor AUTHORIZATION buddy_executor_owner;
        CREATE SCHEMA fake_provider AUTHORIZATION buddy_fake_provider_owner;

        -- Absence is not opt-in. In particular, upgrading does not enroll any
        -- existing goal, populate a target list, or change a stop switch.
        CREATE TABLE goals.fixture_publish_requirements (
            goal_id uuid PRIMARY KEY REFERENCES goals.goals(id)
        );
        ALTER TABLE goals.fixture_publish_requirements OWNER TO buddy_goals_owner;
        ALTER TABLE goals.fixture_publish_requirements ENABLE ROW LEVEL SECURITY;
        GRANT SELECT ON goals.fixture_publish_requirements TO
            buddy_workflow_worker, buddy_gateway, buddy_executor_service;
        GRANT INSERT ON goals.fixture_publish_requirements TO buddy_workflow_worker;
        CREATE POLICY read_requirement ON goals.fixture_publish_requirements FOR SELECT
            TO buddy_workflow_worker, buddy_gateway, buddy_executor_service
            USING (goals.managed_workflow(goal_id));
        CREATE POLICY pin_requirement ON goals.fixture_publish_requirements FOR INSERT
            TO buddy_workflow_worker WITH CHECK (
                EXISTS (SELECT 1 FROM goals.goals g WHERE g.id = goal_id
                        AND g.status = 'COMMITTED')
                AND NOT EXISTS (SELECT 1 FROM plans.plan_revisions r
                                WHERE r.goal_id = fixture_publish_requirements.goal_id)
            );

        CREATE TABLE policy.settings (
            project_id uuid PRIMARY KEY REFERENCES identity.projects(id),
            policy_version integer NOT NULL DEFAULT 1 CHECK (policy_version BETWEEN 1 AND 10000),
            enabled boolean NOT NULL DEFAULT false,
            kill_switch boolean NOT NULL DEFAULT true,
            targets text[] NOT NULL DEFAULT '{}'
                CHECK (targets <@ ARRAY['demo-a','demo-b']::text[] AND cardinality(targets) <= 2),
            max_attempts integer NOT NULL DEFAULT 2 CHECK (max_attempts BETWEEN 1 AND 3)
        );
        CREATE TABLE policy.action_proposals (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            actor_scope_id text NOT NULL CHECK (actor_scope_id = actor_id::text),
            plan_revision integer NOT NULL,
            task_id text NOT NULL,
            target_id text NOT NULL CHECK (target_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            action_hash text NOT NULL CHECK (action_hash ~ '^[0-9a-f]{64}$'),
            canonical_json text NOT NULL CHECK (octet_length(canonical_json) BETWEEN 2 AND 4096),
            policy_version integer CHECK (policy_version BETWEEN 1 AND 10000),
            state text NOT NULL CHECK (state IN (
                'DENIED', 'ALLOWED_INTERNAL', 'NEEDS_APPROVAL', 'APPROVED',
                'EXPIRED', 'REVOKED', 'INVALIDATED'
            )),
            version integer NOT NULL DEFAULT 1 CHECK (version BETWEEN 1 AND 10000),
            expires_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CHECK (policy_version IS NOT NULL OR state = 'DENIED'),
            UNIQUE (goal_id, plan_revision, task_id),
            UNIQUE (id, goal_id, project_id),
            UNIQUE (id, action_hash, actor_id, project_id, policy_version),
            FOREIGN KEY (goal_id, project_id, actor_id)
                REFERENCES goals.goals(id, project_id, actor_id),
            FOREIGN KEY (goal_id, project_id, plan_revision, task_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id)
        );
        CREATE TABLE policy.policy_decisions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            action_id uuid NOT NULL REFERENCES policy.action_proposals(id),
            outcome text NOT NULL CHECK (outcome IN ('DENY', 'ALLOW', 'NEEDS_APPROVAL')),
            reason text NOT NULL CHECK (reason ~ '^[a-z][a-z0-9_]{0,99}$'),
            policy_version integer CHECK (policy_version BETWEEN 1 AND 10000),
            created_at timestamptz NOT NULL DEFAULT now(),
            CHECK (policy_version IS NOT NULL OR outcome = 'DENY')
        );
        CREATE INDEX policy_decision_history ON policy.policy_decisions (action_id, created_at);
        CREATE TABLE policy.approvals (
            id uuid PRIMARY KEY,
            action_id uuid NOT NULL,
            action_hash text NOT NULL,
            actor_id uuid NOT NULL,
            project_id uuid NOT NULL,
            actor_scope_id text NOT NULL CHECK (actor_scope_id = actor_id::text),
            policy_version integer NOT NULL,
            expected_version integer NOT NULL CHECK (expected_version BETWEEN 1 AND 9999),
            decision text NOT NULL CHECK (decision IN ('approve', 'decline', 'revoke')),
            expires_at timestamptz NOT NULL,
            request_hash text NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
            idempotency_hash text NOT NULL CHECK (idempotency_hash ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (action_id, idempotency_hash),
            UNIQUE (action_id, expected_version),
            UNIQUE (id, action_id, action_hash),
            FOREIGN KEY (action_id, action_hash, actor_id, project_id, policy_version)
                REFERENCES policy.action_proposals(id, action_hash, actor_id, project_id, policy_version)
        );
        ALTER TABLE policy.settings OWNER TO buddy_policy_owner;
        ALTER TABLE policy.action_proposals OWNER TO buddy_policy_owner;
        ALTER TABLE policy.policy_decisions OWNER TO buddy_policy_owner;
        ALTER TABLE policy.approvals OWNER TO buddy_policy_owner;
        ALTER TABLE notifier.outbox ALTER COLUMN question_id DROP NOT NULL,
            ADD COLUMN action_id uuid UNIQUE,
            ADD FOREIGN KEY (action_id, goal_id, project_id)
                REFERENCES policy.action_proposals(id, goal_id, project_id),
            DROP CONSTRAINT outbox_template_check,
            ADD CHECK ((template = 'owner_question' AND question_id IS NOT NULL AND action_id IS NULL)
                    OR (template = 'action_approval' AND action_id IS NOT NULL AND question_id IS NULL));

        GRANT USAGE ON SCHEMA policy TO buddy_gateway, buddy_workflow_worker,
            buddy_executor_service, buddy_workflow_bridge_owner, buddy_goals_owner;
        GRANT SELECT ON policy.settings, policy.action_proposals, policy.policy_decisions
            TO buddy_gateway, buddy_workflow_worker, buddy_executor_service;
        GRANT INSERT ON policy.action_proposals TO buddy_workflow_worker;
        GRANT UPDATE (state, version) ON policy.action_proposals TO buddy_gateway, buddy_workflow_worker;
        GRANT SELECT, INSERT ON policy.approvals TO buddy_gateway;
        GRANT SELECT (id, action_id, action_hash, actor_id, project_id, actor_scope_id,
            policy_version, expected_version, decision, expires_at, created_at)
            ON policy.approvals TO buddy_workflow_worker, buddy_executor_service;
        GRANT INSERT ON policy.policy_decisions TO buddy_gateway, buddy_workflow_worker, buddy_executor_service;

        GRANT USAGE ON SCHEMA goals, plans, tasks, identity, audit TO buddy_executor_service;
        GRANT EXECUTE ON FUNCTION goals.managed_workflow(uuid)
            TO buddy_executor_service, buddy_gateway;
        GRANT EXECUTE ON FUNCTION goals.workflow_run(uuid) TO buddy_executor_service;
        GRANT SELECT (id, active, scope_key) ON identity.projects TO buddy_executor_service;
        GRANT SELECT (id, active) ON identity.identities TO buddy_executor_service;
        GRANT SELECT (actor_id, project_id, active, role) ON identity.memberships TO buddy_executor_service;
        GRANT SELECT (id, project_id, actor_id, status, intent, target, criteria, constraints, draft_digest)
            ON goals.goals TO buddy_executor_service;
        GRANT SELECT (project_id, goal_id, revision, status, payload, plan_hash)
            ON plans.plan_revisions TO buddy_executor_service;
        GRANT SELECT ON tasks.tasks, tasks.task_results, tasks.task_attempts,
            tasks.strategy_selections, tasks.task_dependencies TO buddy_executor_service;
        CREATE POLICY read_managed ON goals.goals FOR SELECT TO buddy_executor_service
            USING (goals.managed_workflow(id));
        DO $scope$
        DECLARE relation regclass;
        BEGIN
            FOREACH relation IN ARRAY ARRAY[
                'plans.plan_revisions', 'tasks.tasks', 'tasks.task_results',
                'tasks.task_attempts', 'tasks.strategy_selections', 'tasks.task_dependencies'
            ]::regclass[] LOOP
                EXECUTE format(
                    'CREATE POLICY read_managed ON %s FOR SELECT TO buddy_executor_service
                        USING (goals.managed_workflow(goal_id))', relation
                );
            END LOOP;
        END
        $scope$;
        ALTER TABLE policy.action_proposals ENABLE ROW LEVEL SECURITY;
        CREATE POLICY read_proposals ON policy.action_proposals FOR SELECT
            TO buddy_gateway, buddy_workflow_worker, buddy_executor_service
            USING (goals.managed_workflow(goal_id));
        CREATE POLICY bridge_read ON policy.action_proposals FOR SELECT
            TO buddy_workflow_bridge_owner USING (true);
        CREATE POLICY propose ON policy.action_proposals FOR INSERT TO buddy_workflow_worker
            WITH CHECK (goals.managed_workflow(goal_id) AND version = 1
                        AND state IN ('NEEDS_APPROVAL','DENIED','ALLOWED_INTERNAL'));
        CREATE POLICY service_transition ON policy.action_proposals FOR UPDATE
            TO buddy_workflow_worker, buddy_gateway USING (goals.managed_workflow(goal_id));

        GRANT INSERT ON audit.audit_events TO buddy_executor_service;
        ALTER TABLE audit.audit_events DROP CONSTRAINT audit_event_kind;
        ALTER TABLE audit.audit_events ADD CONSTRAINT audit_event_kind CHECK (
            event IN ('identity_denied', 'inbound_received', 'inbound_rejected', 'inbound_conflict',
                'inbox_reviewed', 'inbox_dismissed', 'review_denied', 'suggestion_created',
                'suggestion_accepted', 'suggestion_dismissed', 'conversation_created',
                'intent_draft_created', 'intent_draft_edited', 'goal_committed', 'goal_plan_validated',
                'goal_cancel_requested', 'goal_state_changed', 'goal_replanned_fixture',
                'goal_finalization_unconfirmed', 'task_state_changed', 'question_created',
                'question_answered', 'question_declined', 'question_expired', 'question_cancelled',
                'action_proposed', 'action_approved', 'action_declined', 'action_revoked',
                'action_expired', 'action_invalidated', 'policy_decision', 'action_reserved',
                'action_executing', 'action_succeeded', 'action_failed', 'action_unknown',
                'action_reconciled', 'action_review')
        );
    """)
    op.execute("""
        CREATE SEQUENCE executor.fences AS bigint NO CYCLE;
        ALTER SEQUENCE executor.fences OWNER TO buddy_executor_owner;
        CREATE TABLE executor.action_ledger (
            action_id uuid PRIMARY KEY,
            action_hash text NOT NULL,
            approval_id uuid NOT NULL,
            resource_key text NOT NULL CHECK (octet_length(resource_key) BETWEEN 1 AND 256),
            state text NOT NULL CHECK (state IN (
                'RESERVED', 'EXECUTING', 'SUCCEEDED', 'FAILED_DEFINITE',
                'UNKNOWN', 'RECONCILING', 'MANUAL_REVIEW'
            )),
            fence bigint NOT NULL UNIQUE CHECK (fence > 0),
            claim_token uuid NOT NULL,
            attempt_no integer NOT NULL CHECK (attempt_no BETWEEN 1 AND 3),
            external_ref text CHECK (octet_length(external_ref) BETWEEN 1 AND 256),
            receipt_digest text CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
            retryable boolean NOT NULL DEFAULT false,
            reconcile_count integer NOT NULL DEFAULT 0 CHECK (reconcile_count >= 0),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CHECK ((state = 'SUCCEEDED') = (external_ref IS NOT NULL)),
            CHECK ((state = 'SUCCEEDED') = (receipt_digest IS NOT NULL)),
            CHECK (NOT retryable OR state = 'FAILED_DEFINITE'),
            FOREIGN KEY (approval_id, action_id, action_hash)
                REFERENCES policy.approvals(id, action_id, action_hash),
            UNIQUE (action_id, resource_key, fence)
        );
        CREATE TABLE executor.action_attempts (
            action_id uuid NOT NULL,
            attempt_no integer NOT NULL CHECK (attempt_no BETWEEN 1 AND 3),
            fence bigint NOT NULL UNIQUE CHECK (fence > 0),
            approval_id uuid NOT NULL UNIQUE REFERENCES policy.approvals(id),
            state text NOT NULL CHECK (state IN (
                'RESERVED', 'EXECUTING', 'SUCCEEDED', 'FAILED_DEFINITE',
                'UNKNOWN', 'RECONCILING', 'MANUAL_REVIEW'
            )),
            started_at timestamptz NOT NULL DEFAULT now(),
            ended_at timestamptz,
            PRIMARY KEY (action_id, attempt_no),
            UNIQUE (action_id, attempt_no, fence, approval_id, state),
            FOREIGN KEY (action_id) REFERENCES executor.action_ledger(action_id)
                DEFERRABLE INITIALLY DEFERRED
        );
        ALTER TABLE executor.action_ledger ADD CONSTRAINT current_attempt
            FOREIGN KEY (action_id, attempt_no, fence, approval_id, state)
                REFERENCES executor.action_attempts(action_id, attempt_no, fence, approval_id, state)
                DEFERRABLE INITIALLY DEFERRED;
        CREATE TABLE executor.resource_claims (
            resource_key text PRIMARY KEY,
            action_id uuid NOT NULL UNIQUE,
            fence bigint NOT NULL,
            quarantined boolean NOT NULL DEFAULT false,
            UNIQUE (action_id, resource_key, fence),
            FOREIGN KEY (action_id, resource_key, fence)
                REFERENCES executor.action_ledger(action_id, resource_key, fence)
                DEFERRABLE INITIALLY DEFERRED
        );
        -- Even an accidental release cannot commit while an unresolved
        -- dispatch still owns this resource. Failed-no-effect/success release
        -- in the same short transaction as the attempt and ledger transition.
        ALTER TABLE executor.action_ledger
            ADD COLUMN held_key text GENERATED ALWAYS AS (
                CASE WHEN state NOT IN ('SUCCEEDED','FAILED_DEFINITE') THEN resource_key END
            ) STORED,
            ADD FOREIGN KEY (action_id, held_key, fence)
                REFERENCES executor.resource_claims(action_id, resource_key, fence)
                DEFERRABLE INITIALLY DEFERRED;
        ALTER TABLE executor.action_ledger OWNER TO buddy_executor_owner;
        ALTER TABLE executor.action_attempts OWNER TO buddy_executor_owner;
        ALTER TABLE executor.resource_claims OWNER TO buddy_executor_owner;
        GRANT USAGE ON SCHEMA executor TO buddy_executor_service,
            buddy_gateway, buddy_workflow_worker, buddy_policy_owner;
        GRANT USAGE ON SEQUENCE executor.fences TO buddy_executor_service;
        GRANT SELECT, INSERT ON executor.action_ledger, executor.action_attempts,
            executor.resource_claims TO buddy_executor_service;
        GRANT UPDATE (approval_id, state, fence, claim_token, attempt_no, external_ref,
            receipt_digest, retryable, reconcile_count, updated_at) ON executor.action_ledger
            TO buddy_executor_service;
        GRANT UPDATE (state, ended_at) ON executor.action_attempts TO buddy_executor_service;
        GRANT UPDATE (quarantined), DELETE ON executor.resource_claims TO buddy_executor_service;
        GRANT SELECT (action_id, action_hash, approval_id, resource_key, state, fence, attempt_no,
            external_ref, receipt_digest, retryable, reconcile_count, updated_at) ON executor.action_ledger
            TO buddy_workflow_worker, buddy_policy_owner;
        GRANT SELECT ON executor.action_attempts TO buddy_workflow_worker;
        GRANT SELECT (action_id, approval_id, attempt_no, state, fence) ON executor.action_attempts
            TO buddy_policy_owner;

        CREATE FUNCTION executor.validate_transition() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
        DECLARE valid boolean;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                valid := NEW.state = 'RESERVED' AND NEW.attempt_no = 1;
            ELSIF OLD.state = 'FAILED_DEFINITE' THEN
                valid := OLD.retryable AND NEW.state = 'RESERVED'
                    AND NEW.attempt_no = OLD.attempt_no + 1 AND NEW.fence > OLD.fence
                    AND NEW.approval_id <> OLD.approval_id AND NEW.claim_token <> OLD.claim_token;
            ELSE
                valid := (NEW.attempt_no, NEW.fence, NEW.approval_id) =
                        (OLD.attempt_no, OLD.fence, OLD.approval_id)
                    AND (
                        (OLD.state = 'RESERVED' AND NEW.state IN ('EXECUTING','UNKNOWN','FAILED_DEFINITE'))
                        OR (OLD.state = 'EXECUTING' AND NEW.state IN ('SUCCEEDED','UNKNOWN','FAILED_DEFINITE'))
                        OR (OLD.state = 'UNKNOWN' AND NEW.state IN ('RECONCILING','MANUAL_REVIEW'))
                        OR (OLD.state = 'RECONCILING' AND NEW.state IN
                            ('RECONCILING','SUCCEEDED','UNKNOWN','MANUAL_REVIEW','FAILED_DEFINITE'))
                        OR (OLD.state IN ('RESERVED','EXECUTING','UNKNOWN')
                            AND (to_jsonb(OLD) - 'updated_at') = (to_jsonb(NEW) - 'updated_at'))
                    );
            END IF;
            IF valid IS NOT TRUE THEN
                RAISE EXCEPTION 'INVALID_LEDGER_TRANSITION' USING ERRCODE = '23514';
            END IF;
            -- Lease age and after-the-fact reconciliation never reauthorize a
            -- send. Apply live prerequisites only on a new reserve/send edge.
            IF TG_OP = 'UPDATE' AND OLD.state = NEW.state THEN RETURN NEW; END IF;
            IF NEW.state IN ('RESERVED','EXECUTING') AND NOT EXISTS (
                SELECT 1 FROM policy.action_proposals p
                JOIN policy.approvals a ON a.action_id = p.id
                JOIN policy.settings s ON s.project_id = p.project_id
                JOIN goals.goals g ON g.id = p.goal_id
                JOIN goals.fixture_publish_requirements f ON f.goal_id = g.id
                JOIN identity.memberships m ON (m.actor_id, m.project_id) = (p.actor_id, p.project_id)
                JOIN identity.identities i ON i.id = p.actor_id
                JOIN identity.projects j ON j.id = p.project_id
                WHERE p.id = NEW.action_id AND p.action_hash = NEW.action_hash
                    AND g.status = 'RUNNING' AND p.target_id = NEW.resource_key
                    AND m.active AND m.role = 'owner' AND i.active AND j.active
                    AND p.action_hash = encode(sha256(convert_to(p.canonical_json,'UTF8')), 'hex')
                    AND a.id = NEW.approval_id AND a.decision = 'approve'
                    AND a.expected_version + 1 = p.version AND p.state = 'APPROVED'
                    AND a.expires_at > clock_timestamp() AND p.expires_at >= a.expires_at
                    AND s.enabled AND NOT s.kill_switch AND s.policy_version = p.policy_version
                    AND policy.publish_scope_allowed(p.goal_id)
                    AND p.target_id = ANY(s.targets) AND NEW.attempt_no <= s.max_attempts
                    AND EXISTS (
                        SELECT 1 FROM plans.plan_revisions v
                        JOIN tasks.tasks review USING (goal_id,project_id,revision)
                        WHERE (v.goal_id,v.project_id,v.revision) =
                              (p.goal_id,p.project_id,p.plan_revision)
                            AND v.status='ACTIVE' AND review.task_id=p.task_id AND review.required
                            AND review.capability_id='reviewer.verify'
                            AND NOT EXISTS (SELECT 1 FROM plans.plan_revisions newer
                                WHERE newer.goal_id=v.goal_id AND newer.revision>v.revision)
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM tasks.tasks t
                        WHERE (t.goal_id,t.project_id,t.revision) =
                              (p.goal_id,p.project_id,p.plan_revision)
                            AND t.required AND (t.status <> 'COMPLETED' OR NOT EXISTS (
                                SELECT 1 FROM tasks.task_results r
                                JOIN tasks.task_attempts a2 ON a2.id=r.attempt_id
                                    AND a2.evidence_ref=r.id AND a2.fence=t.fence
                                WHERE (r.goal_id,r.project_id,r.revision,r.task_id) =
                                      (t.goal_id,t.project_id,t.revision,t.task_id)
                                    AND a2.status IN ('COMPLETED','REUSED') AND r.verified
                                    AND r.valid_until > clock_timestamp()
                            ))
                    )
            ) THEN
                RAISE EXCEPTION 'INACTIVE_APPROVAL' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END
        $guard$;
        ALTER FUNCTION executor.validate_transition() OWNER TO buddy_executor_owner;
        REVOKE ALL ON FUNCTION executor.validate_transition() FROM PUBLIC;
        CREATE TRIGGER ledger_edges AFTER INSERT OR UPDATE ON executor.action_ledger
            FOR EACH ROW EXECUTE FUNCTION executor.validate_transition();

        -- Provider-owned, deliberately independent of operational FKs and
        -- transactions. A no-effect proof fences only the matching attempt.
        CREATE TABLE fake_provider.effects (
            action_id uuid PRIMARY KEY,
            target_key text NOT NULL,
            action_hash text NOT NULL CHECK (action_hash ~ '^[0-9a-f]{64}$'),
            receipt_digest text NOT NULL CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE fake_provider.no_effect (
            action_id uuid NOT NULL,
            fence bigint NOT NULL CHECK (fence >= 1),
            target_key text NOT NULL,
            action_hash text NOT NULL CHECK (action_hash ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (action_id, fence)
        );
        ALTER TABLE fake_provider.effects OWNER TO buddy_fake_provider_owner;
        ALTER TABLE fake_provider.no_effect OWNER TO buddy_fake_provider_owner;
        GRANT USAGE ON SCHEMA fake_provider TO buddy_fake_provider;
        GRANT SELECT, INSERT ON fake_provider.effects, fake_provider.no_effect TO buddy_fake_provider;
    """)
    op.execute("""
        -- SELECT FOR SHARE needs an UPDATE privilege. Only a NOLOGIN
        -- definer receives it; the caller cannot alter identity or settings.
        GRANT UPDATE (active) ON identity.projects, identity.identities, identity.memberships
            TO buddy_goals_owner;
        GRANT SELECT (project_id), UPDATE (enabled) ON policy.settings TO buddy_goals_owner;
        CREATE FUNCTION policy.lock_scope(p_project uuid, p_actor uuid, p_goal uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER
        SET search_path = pg_catalog AS $scope$
        BEGIN
            PERFORM 1 FROM identity.projects p WHERE p.id = p_project AND p.active FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM identity.identities i WHERE i.id = p_actor AND i.active FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM identity.memberships m WHERE m.actor_id = p_actor
                AND m.project_id = p_project AND m.active AND m.role = 'owner' FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM policy.settings s WHERE s.project_id = p_project FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM goals.goals g WHERE g.id = p_goal AND g.actor_id = p_actor
                AND g.project_id = p_project AND goals.managed_workflow(g.id) FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM pg_advisory_xact_lock(
                hashtextextended('plan:' || p_project::text || ':' || p_goal::text, 0)
            );
            RETURN true;
        END
        $scope$;
        ALTER FUNCTION policy.lock_scope(uuid, uuid, uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION policy.lock_scope(uuid, uuid, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.lock_scope(uuid, uuid, uuid)
            TO buddy_executor_service, buddy_gateway, buddy_workflow_worker;

        CREATE FUNCTION policy.lock_action(p_action uuid) RETURNS boolean
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog AS $action$
        BEGIN
            PERFORM 1 FROM policy.action_proposals WHERE id = p_action FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM policy.approvals WHERE action_id = p_action
                ORDER BY expected_version FOR SHARE;
            RETURN true;
        END
        $action$;
        ALTER FUNCTION policy.lock_action(uuid) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.lock_action(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.lock_action(uuid)
            TO buddy_executor_service, buddy_gateway, buddy_workflow_worker;

        -- A clarification can restrict this fixture but never supplies an
        -- authorization. Do not give Executor raw answers or question text.
        CREATE FUNCTION policy.publish_scope_allowed(p_goal uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $questions$
            SELECT NOT EXISTS (
                SELECT 1 FROM owner_decisions.questions q
                LEFT JOIN owner_decisions.answers a ON a.question_id=q.id
                WHERE q.goal_id=p_goal AND (
                    a.choice_id = 'review_only'
                    OR q.state IN ('OPEN','DECLINED','EXPIRED')
                    OR (q.state='ANSWERED' AND (
                        q.question_text_ref <> 'confirm_fixture_scope'
                        OR a.response_kind IS DISTINCT FROM 'choice'
                        OR a.choice_id IS DISTINCT FROM 'continue'
                    ))
                )
            )
        $questions$;
        ALTER FUNCTION policy.publish_scope_allowed(uuid) OWNER TO buddy_owner_decisions_owner;
        REVOKE ALL ON FUNCTION policy.publish_scope_allowed(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.publish_scope_allowed(uuid)
            TO buddy_executor_service, buddy_gateway, buddy_workflow_worker, buddy_policy_owner;

        -- Status and budget reads are actor/project scoped. No direct gateway
        -- access to ledger rows, lease tokens, attempts, or provider records.
        GRANT USAGE ON SCHEMA identity TO buddy_policy_owner;
        GRANT SELECT (id, active) ON identity.identities, identity.projects TO buddy_policy_owner;
        GRANT SELECT (actor_id, project_id, active, role) ON identity.memberships TO buddy_policy_owner;
        CREATE FUNCTION executor.owner_receipt(p_project uuid, p_actor uuid, p_action uuid)
        RETURNS TABLE(action_id uuid, action_hash text, state text, receipt_digest text,
                      attempt_no integer, updated_at timestamptz)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $receipt$
            SELECT p.id, p.action_hash, coalesce(l.state, 'NOT_STARTED'),
                   l.receipt_digest, l.attempt_no, l.updated_at
            FROM policy.action_proposals p
            JOIN identity.memberships m ON (m.actor_id, m.project_id) = (p.actor_id, p.project_id)
            JOIN identity.identities i ON i.id = m.actor_id
            JOIN identity.projects s ON s.id = m.project_id
            LEFT JOIN executor.action_ledger l ON l.action_id = p.id
            LEFT JOIN executor.action_attempts t ON (t.action_id, t.attempt_no, t.fence, t.approval_id)
                = (l.action_id, l.attempt_no, l.fence, l.approval_id)
            WHERE p.id = p_action AND p.project_id = p_project AND p.actor_id = p_actor
                AND m.role='owner' AND m.active AND i.active AND s.active
                AND p.action_hash = encode(sha256(convert_to(p.canonical_json,'UTF8')), 'hex')
                AND (l.action_id IS NULL OR (
                    l.action_hash = p.action_hash AND l.resource_key = p.target_id
                    AND t.state = l.state AND (l.state <> 'SUCCEEDED' OR (
                        l.external_ref = 'fake_publish:' || p.id::text
                        AND l.receipt_digest = encode(sha256(
                            convert_to('fake_publish:v1','UTF8') || decode('00','hex')
                            || convert_to(p.id::text,'UTF8') || decode('00','hex')
                            || convert_to(p.target_id,'UTF8') || decode('00','hex')
                            || convert_to(p.action_hash,'UTF8')
                        ), 'hex')
                    ))
                ))
        $receipt$;
        ALTER FUNCTION executor.owner_receipt(uuid, uuid, uuid) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION executor.owner_receipt(uuid, uuid, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION executor.owner_receipt(uuid, uuid, uuid) TO buddy_gateway;

        CREATE FUNCTION policy.attempt_budget(p_project uuid, p_actor uuid, p_action uuid)
        RETURNS TABLE(attempt_no integer, state text)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $budget$
            SELECT r.attempt_no, r.state FROM executor.owner_receipt(p_project,p_actor,p_action) r
            WHERE r.attempt_no IS NOT NULL
        $budget$;
        ALTER FUNCTION policy.attempt_budget(uuid, uuid, uuid) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.attempt_budget(uuid, uuid, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.attempt_budget(uuid, uuid, uuid)
            TO buddy_gateway, buddy_executor_service, buddy_workflow_worker;

        CREATE FUNCTION policy.advance_version() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $version$
        BEGIN
            IF NEW.policy_version < OLD.policy_version OR NEW.project_id <> OLD.project_id THEN
                RAISE EXCEPTION 'STALE_POLICY' USING ERRCODE = '23514';
            END IF;
            IF NEW.policy_version = OLD.policy_version AND NEW IS DISTINCT FROM OLD THEN
                NEW.policy_version := OLD.policy_version + 1;
            END IF;
            RETURN NEW;
        END
        $version$;
        ALTER FUNCTION policy.advance_version() OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.advance_version() FROM PUBLIC;
        CREATE TRIGGER advance_policy BEFORE UPDATE ON policy.settings
            FOR EACH ROW EXECUTE FUNCTION policy.advance_version();

        CREATE FUNCTION policy.retry_allowed(p_action uuid, p_version integer)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog AS $retry$
            SELECT EXISTS (
                SELECT 1 FROM policy.action_proposals p
                JOIN policy.settings s ON s.project_id = p.project_id
                JOIN identity.memberships m ON (m.actor_id,m.project_id) = (p.actor_id,p.project_id)
                JOIN identity.identities i ON i.id = p.actor_id
                JOIN identity.projects j ON j.id = p.project_id
                JOIN executor.action_ledger l ON l.action_id = p.id AND l.action_hash = p.action_hash
                JOIN policy.approvals a ON a.id = l.approval_id AND a.action_id = p.id
                JOIN executor.action_attempts t ON t.action_id = l.action_id
                    AND t.attempt_no = l.attempt_no AND t.approval_id = a.id AND t.fence = l.fence
                WHERE p.id = p_action AND p.version = p_version AND p.state = 'APPROVED'
                    AND m.active AND m.role='owner' AND i.active AND j.active
                    AND policy.publish_scope_allowed(p.goal_id) AND p.target_id = ANY(s.targets)
                    AND a.expected_version + 1 = p.version AND a.decision = 'approve'
                    AND l.state = 'FAILED_DEFINITE' AND t.state = l.state AND l.retryable
                    AND p.expires_at > clock_timestamp() AND s.enabled AND NOT s.kill_switch
                    AND s.policy_version = p.policy_version AND l.attempt_no < s.max_attempts
            )
        $retry$;
        ALTER FUNCTION policy.retry_allowed(uuid, integer) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.retry_allowed(uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.retry_allowed(uuid, integer)
            TO buddy_gateway, buddy_workflow_worker;

        -- Workers may invalidate/expire, never authorize. A current owner
        -- decision is a new immutable row, not a mutable authorization flag.
        CREATE FUNCTION policy.validate_transition() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $transition$
        DECLARE d text;
        BEGIN
            IF NEW.version <> OLD.version + 1 OR OLD.state NOT IN ('APPROVED','NEEDS_APPROVAL') THEN
                RAISE EXCEPTION 'STALE_ACTION' USING ERRCODE = '23514';
            END IF;
            IF NEW.state IN ('INVALIDATED','EXPIRED') THEN RETURN NEW; END IF;
            SELECT a.decision INTO d FROM policy.approvals a
                WHERE a.action_id = OLD.id AND a.expected_version = OLD.version
                    AND a.xmin = pg_current_xact_id()::xid
                    AND a.expires_at <= OLD.expires_at AND a.expires_at > clock_timestamp();
            IF NOT FOUND OR NOT (
                (d = 'approve' AND NEW.state = 'APPROVED' AND
                    (OLD.state = 'NEEDS_APPROVAL' OR policy.retry_allowed(OLD.id, OLD.version)))
                OR (d = 'decline' AND OLD.state = 'NEEDS_APPROVAL' AND NEW.state = 'DENIED')
                OR (d = 'revoke' AND OLD.state = 'APPROVED' AND NEW.state = 'REVOKED')
            ) THEN
                RAISE EXCEPTION 'ACTION_EVENT_REQUIRED' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END
        $transition$;
        ALTER FUNCTION policy.validate_transition() OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.validate_transition() FROM PUBLIC;
        CREATE TRIGGER action_edges BEFORE UPDATE OF state, version ON policy.action_proposals
            FOR EACH ROW EXECUTE FUNCTION policy.validate_transition();
    """)
    op.execute("""
        ALTER TABLE workflow_bridge.deliveries DROP CONSTRAINT deliveries_signal_kind_check,
            ADD CONSTRAINT deliveries_signal_kind_check
                CHECK (signal_kind IN ('answer', 'cancel', 'approval', 'revoke')),
            ADD COLUMN approval_event_id uuid UNIQUE REFERENCES policy.approvals(id),
            ADD CHECK (((signal_kind IN ('approval', 'revoke')) IS TRUE)
                = (approval_event_id IS NOT NULL));
        GRANT SELECT (id, action_id, actor_id, project_id, decision, expected_version, xmin)
            ON policy.approvals TO buddy_workflow_bridge_owner;
        GRANT SELECT (id, goal_id, actor_id, project_id, state, version, xmin)
            ON policy.action_proposals TO buddy_workflow_bridge_owner;

        -- A cancel can arrive while accounting for an uncertain effect.
        -- Only the worker may read this one durable bit; the relay already
        -- owns delivery, and acknowledgement is not required for intent.
        CREATE FUNCTION goals.cancel_requested(p_goal uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $intent$
            SELECT EXISTS (
                SELECT 1 FROM workflow_bridge.deliveries d
                WHERE d.goal_id = p_goal AND d.signal_kind = 'cancel'
            )
        $intent$;
        ALTER FUNCTION goals.cancel_requested(uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.cancel_requested(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION goals.cancel_requested(uuid) TO buddy_workflow_worker;

        CREATE OR REPLACE FUNCTION goals.request_cancel(
            p_project uuid, p_actor uuid, p_goal uuid, p_expected_version integer
        ) RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path = pg_catalog AS $cancel$
        DECLARE
            g_status text;
            g_version integer;
        BEGIN
            SELECT g.status, g.version INTO g_status, g_version
            FROM goals.goals g
            JOIN identity.memberships m ON (m.actor_id, m.project_id) = (g.actor_id, g.project_id)
            JOIN identity.identities i ON i.id = m.actor_id
            JOIN identity.projects p ON p.id = m.project_id
            WHERE g.id = p_goal AND g.project_id = p_project AND g.actor_id = p_actor
              AND i.active AND p.active AND m.active AND m.role = 'owner'
              AND goals.managed_workflow(g.id)
            FOR NO KEY UPDATE OF g;
            IF NOT FOUND OR p_expected_version < 1 THEN
                RETURN NULL;
            END IF;
            IF g_status = 'CANCEL_REQUESTED' AND p_expected_version = g_version - 1 THEN
                RETURN g_version;
            END IF;
            IF g_version <> p_expected_version OR goals.cancel_requested(p_goal)
               OR g_status NOT IN
                ('COMMITTED','PLANNING','RUNNING','VERIFYING','WAITING_OWNER','UNCERTAIN') THEN
                RETURN NULL;
            END IF;
            UPDATE goals.goals SET status = 'CANCEL_REQUESTED', version = g_version + 1
            WHERE id = p_goal;
            RETURN g_version + 1;
        END
        $cancel$;

        -- Keep the P04 implementation intact behind this one public port.
        ALTER FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text)
            RENAME TO enqueue_workflow;
        REVOKE ALL ON FUNCTION workflow_bridge.enqueue_workflow(uuid, uuid, text, uuid, text)
            FROM buddy_gateway;
        CREATE FUNCTION workflow_bridge.enqueue(
            p_id uuid, p_goal_id uuid, p_kind text, p_subject_ref uuid, p_signal_kind text
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $enqueue$
        DECLARE prior record;
        BEGIN
            IF p_signal_kind IS NULL OR p_signal_kind NOT IN ('approval','revoke') THEN
                RETURN workflow_bridge.enqueue_workflow(
                    p_id, p_goal_id, p_kind, p_subject_ref, p_signal_kind
                );
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('command:' || p_id::text, 0));
            SELECT c.kind, c.subject_ref, d.goal_id, d.signal_kind, d.approval_event_id INTO prior
                FROM workflow_bridge.command_outbox c
                LEFT JOIN workflow_bridge.deliveries d ON d.command_id = c.id
                WHERE c.id = p_id;
            IF FOUND THEN
                IF prior.approval_event_id IS NULL OR
                    (prior.kind, prior.subject_ref, prior.goal_id, prior.signal_kind)
                    IS DISTINCT FROM (p_kind, p_subject_ref, p_goal_id, p_signal_kind) THEN
                    RAISE EXCEPTION 'COMMAND_CONFLICT' USING ERRCODE = '23505';
                END IF;
                RETURN p_id;
            END IF;

            IF p_kind IS DISTINCT FROM 'workflow.signal' OR NOT EXISTS (
                SELECT 1 FROM policy.approvals a
                JOIN policy.action_proposals b ON b.id = a.action_id
                JOIN goals.goals g ON (g.id, g.project_id, g.actor_id)
                    = (b.goal_id, a.project_id, a.actor_id)
                JOIN identity.memberships m ON (m.actor_id, m.project_id) = (g.actor_id, g.project_id)
                JOIN identity.identities i ON i.id = m.actor_id
                JOIN identity.projects p ON p.id = m.project_id
                JOIN workflow_bridge.deliveries d ON d.goal_id = g.id AND d.signal_kind IS NULL
                WHERE g.id = p_goal_id AND a.id = p_subject_ref
                    AND NOT EXISTS (SELECT 1 FROM owner_decisions.answers x WHERE x.id = a.id)
                    AND m.role = 'owner' AND m.active AND i.active AND p.active
                    AND a.xmin = pg_current_xact_id()::xid AND b.xmin = pg_current_xact_id()::xid
                    AND b.version = a.expected_version + 1
                    AND (
                        (p_signal_kind = 'approval' AND g.status IN ('RUNNING','VERIFYING','WAITING_OWNER')
                            AND ((a.decision = 'approve' AND b.state = 'APPROVED')
                              OR (a.decision = 'decline' AND b.state = 'DENIED')))
                        OR (p_signal_kind = 'revoke' AND a.decision = 'revoke' AND b.state = 'REVOKED')
                    )
            ) THEN
                RAISE EXCEPTION 'COMMAND_SCOPE_REJECTED' USING ERRCODE = '23514';
            END IF;
            INSERT INTO workflow_bridge.command_outbox (id, kind, subject_ref)
                VALUES (p_id, p_kind, p_subject_ref);
            INSERT INTO workflow_bridge.deliveries (command_id, goal_id, signal_kind, approval_event_id)
                VALUES (p_id, p_goal_id, p_signal_kind, p_subject_ref);
            RETURN p_id;
        END
        $enqueue$;
        ALTER FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text)
            OWNER TO buddy_workflow_bridge_owner;
        REVOKE ALL ON FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text)
            TO buddy_gateway;

        -- Prevent even a partially failed service from persisting authorization
        -- without a durable matching wake-up in the same transaction.
        CREATE FUNCTION workflow_bridge.require_decision_signal() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $signal$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM workflow_bridge.deliveries d
                           WHERE d.approval_event_id = NEW.id) THEN
                RAISE EXCEPTION 'DECISION_SIGNAL_REQUIRED' USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END
        $signal$;
        ALTER FUNCTION workflow_bridge.require_decision_signal() OWNER TO buddy_workflow_bridge_owner;
        REVOKE ALL ON FUNCTION workflow_bridge.require_decision_signal() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER require_decision_signal AFTER INSERT ON policy.approvals
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION workflow_bridge.require_decision_signal();
    """)


def downgrade() -> None:
    raise RuntimeError("P05 rollback preserves approval, ledger, provider and workflow evidence")
