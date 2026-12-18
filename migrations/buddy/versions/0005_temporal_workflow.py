"""Add scoped workflow delivery, fenced synthetic task results and owner decisions."""

from alembic import op

revision = "0005_temporal_workflow"
down_revision = "0004_goals_planning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY[
                'buddy_owner_decisions_owner', 'buddy_notifier_owner',
                'buddy_workflow_relay', 'buddy_workflow_worker'
            ] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_workflow_relay LOGIN;
            ALTER ROLE buddy_workflow_worker LOGIN;
            EXECUTE format(
                'GRANT CONNECT ON DATABASE %I TO buddy_workflow_relay, buddy_workflow_worker',
                current_database()
            );
        END
        $roles$;

        ALTER TABLE goals.goals DROP CONSTRAINT goals_status_check;
        ALTER TABLE goals.goals ADD CONSTRAINT goals_status_check CHECK (status IN (
            'COMMITTED', 'PLANNING', 'RUNNING', 'VERIFYING', 'WAITING_OWNER',
            'CANCEL_REQUESTED', 'UNCERTAIN', 'REQUIRES_REVIEW', 'COMPLETED',
            'FAILED', 'PARTIAL', 'CANCELLED'
        ));

        ALTER TABLE goals.goals ADD COLUMN updated_at timestamptz;
        UPDATE goals.goals SET updated_at = created_at;
        ALTER TABLE goals.goals
            ALTER COLUMN updated_at SET DEFAULT now(),
            ALTER COLUMN updated_at SET NOT NULL;

        CREATE FUNCTION goals.stamp_transition() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $stamp$
        BEGIN
            IF NEW.version <> OLD.version + 1 THEN
                RAISE EXCEPTION 'INVALID_GOAL_VERSION' USING ERRCODE = '23514';
            END IF;
            NEW.updated_at := greatest(OLD.updated_at, statement_timestamp());
            RETURN NEW;
        END
        $stamp$;
        ALTER FUNCTION goals.stamp_transition() OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.stamp_transition() FROM PUBLIC;
        CREATE TRIGGER goal_transition BEFORE UPDATE OF status, version ON goals.goals
            FOR EACH ROW EXECUTE FUNCTION goals.stamp_transition();

        ALTER TABLE tasks.tasks ADD COLUMN fence bigint NOT NULL DEFAULT 0 CHECK (fence >= 0);
        ALTER TABLE tasks.task_attempts
            ADD COLUMN heartbeat_at timestamptz NOT NULL DEFAULT now(),
            ADD COLUMN error_code varchar(100),
            ADD UNIQUE (id, goal_id, project_id, revision, task_id),
            ADD CONSTRAINT attempt_status CHECK (status IN (
                'RUNNING', 'COMPLETED', 'FAILED', 'RETRY_WAIT', 'CANCELLED', 'SUPERSEDED', 'REUSED'
            )) NOT VALID;
        ALTER TABLE tasks.strategy_selections
            ADD UNIQUE (logical_work_id, goal_id, project_id, revision, task_id);
        CREATE TABLE tasks.task_results (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            attempt_id uuid NOT NULL UNIQUE,
            logical_work_id uuid NOT NULL UNIQUE,
            evidence_digest char(64) NOT NULL CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
            verified boolean NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            valid_until timestamptz NOT NULL DEFAULT now() + interval '24 hours',
            reused_from uuid CHECK (reused_from <> id),
            UNIQUE (id, goal_id, project_id, task_id),
            UNIQUE (id, attempt_id),
            FOREIGN KEY (reused_from, goal_id, project_id, task_id)
                REFERENCES tasks.task_results(id, goal_id, project_id, task_id),
            FOREIGN KEY (attempt_id, goal_id, project_id, revision, task_id)
                REFERENCES tasks.task_attempts(id, goal_id, project_id, revision, task_id),
            FOREIGN KEY (logical_work_id, goal_id, project_id, revision, task_id)
                REFERENCES tasks.strategy_selections(logical_work_id, goal_id, project_id, revision, task_id)
        );
        ALTER TABLE tasks.task_results OWNER TO buddy_tasks_owner;
        ALTER TABLE tasks.task_attempts ADD CONSTRAINT attempt_evidence
            FOREIGN KEY (evidence_ref, id) REFERENCES tasks.task_results(id, attempt_id) NOT VALID;
        GRANT USAGE ON SCHEMA goals, tasks, plans, model_gateway, audit, identity
            TO buddy_workflow_worker;
        GRANT SELECT ON goals.goals TO buddy_workflow_worker;
        GRANT SELECT (id, scope_key, active) ON identity.projects TO buddy_workflow_worker;
        GRANT UPDATE (status, version) ON goals.goals TO buddy_workflow_worker;
        GRANT SELECT, INSERT ON plans.plan_revisions, tasks.tasks, tasks.task_dependencies,
            tasks.strategy_selections, tasks.task_attempts, tasks.task_results,
            model_gateway.model_usage TO buddy_workflow_worker;
        GRANT UPDATE (status) ON plans.plan_revisions TO buddy_workflow_worker;
        GRANT UPDATE (status, version, fence) ON tasks.tasks TO buddy_workflow_worker;
        GRANT UPDATE (status, evidence_ref, heartbeat_at, ended_at, error_code)
            ON tasks.task_attempts TO buddy_workflow_worker;
        GRANT UPDATE (settled_minor, input_tokens, output_tokens, elapsed_ms, result)
            ON model_gateway.model_usage TO buddy_workflow_worker;
        GRANT SELECT ON tasks.task_results TO buddy_gateway;

        CREATE SCHEMA owner_decisions AUTHORIZATION buddy_owner_decisions_owner;
        CREATE SCHEMA notifier AUTHORIZATION buddy_notifier_owner;
        CREATE TABLE owner_decisions.questions (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            plan_revision integer NOT NULL,
            task_id text,
            kind text NOT NULL CHECK (kind IN ('choice', 'clarification', 'evidence_review')),
            question_text_ref text NOT NULL CHECK (question_text_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            choice_ids jsonb NOT NULL CHECK (jsonb_typeof(choice_ids) = 'array'
                AND jsonb_array_length(choice_ids) <= 10
                AND (kind = 'clarification') = (jsonb_array_length(choice_ids) = 0)),
            expires_at timestamptz NOT NULL,
            state text NOT NULL DEFAULT 'OPEN' CHECK (state IN (
                'OPEN', 'ANSWERED', 'DECLINED', 'EXPIRED', 'CANCELLED'
            )),
            version integer NOT NULL DEFAULT 1 CHECK (version BETWEEN 1 AND 10000),
            decision_digest text NOT NULL CHECK (decision_digest ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (goal_id, plan_revision, question_text_ref),
            UNIQUE (id, goal_id, project_id),
            FOREIGN KEY (goal_id, project_id, plan_revision)
                REFERENCES plans.plan_revisions(goal_id, project_id, revision),
            FOREIGN KEY (goal_id, project_id, plan_revision, task_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id)
        );
        CREATE UNIQUE INDEX one_open_question ON owner_decisions.questions(goal_id)
            WHERE state = 'OPEN';
        CREATE TABLE owner_decisions.answers (
            id uuid PRIMARY KEY,
            question_id uuid NOT NULL UNIQUE REFERENCES owner_decisions.questions(id),
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            request_hash text NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
            idempotency_hash text NOT NULL CHECK (idempotency_hash ~ '^[0-9a-f]{64}$'),
            response_kind text NOT NULL CHECK (response_kind IN ('choice', 'answer', 'decline')),
            choice_id text CHECK (choice_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            answer_ref text CHECK (answer_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (actor_id, idempotency_hash),
            CHECK ((response_kind = 'choice') = (choice_id IS NOT NULL)),
            CHECK ((response_kind = 'answer') = (answer_ref IS NOT NULL))
        );
        CREATE TABLE notifier.outbox (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            question_id uuid NOT NULL UNIQUE,
            template text NOT NULL CHECK (template = 'owner_question'),
            priority text NOT NULL CHECK (priority = 'P0'),
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (question_id, goal_id, project_id)
                REFERENCES owner_decisions.questions(id, goal_id, project_id)
        );
        ALTER TABLE owner_decisions.questions OWNER TO buddy_owner_decisions_owner;
        ALTER TABLE owner_decisions.answers OWNER TO buddy_owner_decisions_owner;
        ALTER TABLE notifier.outbox OWNER TO buddy_notifier_owner;
        GRANT USAGE ON SCHEMA owner_decisions TO buddy_workflow_worker, buddy_gateway;
        GRANT USAGE ON SCHEMA notifier TO buddy_workflow_worker;
        GRANT SELECT, UPDATE (state, version) ON owner_decisions.questions
            TO buddy_gateway, buddy_workflow_worker;
        GRANT INSERT ON owner_decisions.questions, notifier.outbox TO buddy_workflow_worker;
        GRANT SELECT, INSERT ON owner_decisions.answers TO buddy_gateway;
        GRANT SELECT (question_id, actor_id, response_kind, choice_id, answer_ref)
            ON owner_decisions.answers TO buddy_workflow_worker;

        GRANT INSERT ON audit.audit_events TO buddy_workflow_worker;
        ALTER TABLE audit.audit_events DROP CONSTRAINT audit_event_kind;
        ALTER TABLE audit.audit_events ADD CONSTRAINT audit_event_kind CHECK (
            event IN ('identity_denied', 'inbound_received', 'inbound_rejected', 'inbound_conflict',
                'inbox_reviewed', 'inbox_dismissed', 'review_denied', 'suggestion_created',
                'suggestion_accepted', 'suggestion_dismissed', 'conversation_created',
                'intent_draft_created', 'intent_draft_edited', 'goal_committed', 'goal_plan_validated',
                'goal_cancel_requested', 'goal_state_changed', 'goal_replanned_fixture',
                'goal_finalization_unconfirmed',
                'task_state_changed', 'question_created', 'question_answered',
                'question_declined', 'question_expired', 'question_cancelled')
        );
    """)
    op.execute("""
        CREATE TABLE workflow_bridge.deliveries (
            command_id uuid PRIMARY KEY REFERENCES workflow_bridge.command_outbox(id),
            goal_id uuid NOT NULL REFERENCES goals.goals(id),
            signal_kind text CHECK (signal_kind IN ('answer', 'cancel')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 9),
            claim_token uuid,
            retry_at timestamptz NOT NULL DEFAULT now(),
            delivered_at timestamptz,
            run_id text,
            last_error text CHECK (last_error IN ('TRANSIENT', 'CONFLICT', 'REJECTED', 'EXHAUSTED')),
            CHECK ((run_id IS NOT NULL) = (delivered_at IS NOT NULL)),
            CHECK (delivered_at IS NULL OR (claim_token IS NULL AND last_error IS NULL))
        );
        CREATE UNIQUE INDEX one_start_per_goal ON workflow_bridge.deliveries(goal_id)
            WHERE signal_kind IS NULL;
        CREATE UNIQUE INDEX one_cancel_per_goal ON workflow_bridge.deliveries(goal_id)
            WHERE signal_kind = 'cancel';
        CREATE INDEX pending_deliveries ON workflow_bridge.deliveries(retry_at, command_id)
            WHERE delivered_at IS NULL;
        ALTER TABLE workflow_bridge.deliveries OWNER TO buddy_workflow_bridge_owner;
        GRANT USAGE ON SCHEMA workflow_bridge TO buddy_workflow_relay, buddy_gateway, buddy_goals_owner;
        GRANT SELECT ON workflow_bridge.command_outbox, workflow_bridge.deliveries
            TO buddy_workflow_relay;
        GRANT UPDATE (attempts, claim_token, retry_at, delivered_at, run_id, last_error)
            ON workflow_bridge.deliveries TO buddy_workflow_relay;
        GRANT SELECT (goal_id, signal_kind) ON workflow_bridge.deliveries TO buddy_goals_owner;
        GRANT USAGE ON SCHEMA identity TO buddy_goals_owner, buddy_workflow_bridge_owner, buddy_workflow_worker;
        GRANT SELECT (id, active) ON identity.identities, identity.projects
            TO buddy_goals_owner, buddy_workflow_bridge_owner, buddy_workflow_worker;
        GRANT SELECT (actor_id, project_id, active, role) ON identity.memberships
            TO buddy_goals_owner, buddy_workflow_bridge_owner, buddy_workflow_worker;
        GRANT USAGE ON SCHEMA goals, owner_decisions TO buddy_workflow_bridge_owner;
        GRANT SELECT (id, project_id, actor_id, status, created_at, version, xmin) ON goals.goals
            TO buddy_workflow_bridge_owner;
        GRANT SELECT (goal_id, actor_id, project_id, xmin) ON goals.commit_keys
            TO buddy_workflow_bridge_owner;
        GRANT SELECT (id, goal_id, project_id, state, choice_ids, kind) ON owner_decisions.questions
            TO buddy_workflow_bridge_owner;
        GRANT SELECT (id, question_id, actor_id, response_kind, choice_id, xmin)
            ON owner_decisions.answers TO buddy_workflow_bridge_owner;

        -- ACK publishes an immutable run binding. The relay may read its
        -- ACKs to pin signals, but it cannot change them after committing.
        ALTER TABLE workflow_bridge.deliveries ENABLE ROW LEVEL SECURITY;
        CREATE POLICY read_delivery ON workflow_bridge.deliveries FOR SELECT
            TO buddy_workflow_relay, buddy_goals_owner USING (true);
        CREATE POLICY update_pending_delivery ON workflow_bridge.deliveries FOR UPDATE
            TO buddy_workflow_relay USING (delivered_at IS NULL) WITH CHECK (true);

        -- The worker cannot even read or lock a P03 goal to begin planning.
        -- Delivery acknowledgement is deliberately not required: a launched
        -- workflow may race the relay's ACK or recover from its loss.
        CREATE FUNCTION goals.managed_workflow(p_goal uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $managed$
            SELECT EXISTS (
                SELECT 1 FROM workflow_bridge.deliveries d
                WHERE d.goal_id = p_goal AND d.signal_kind IS NULL
            )
        $managed$;
        ALTER FUNCTION goals.managed_workflow(uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.managed_workflow(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION goals.managed_workflow(uuid) TO buddy_workflow_worker;

        ALTER TABLE goals.goals ENABLE ROW LEVEL SECURITY;
        CREATE POLICY gateway_read ON goals.goals FOR SELECT
            TO buddy_gateway, buddy_workflow_bridge_owner USING (true);
        CREATE POLICY gateway_commit ON goals.goals FOR INSERT TO buddy_gateway
            WITH CHECK (status = 'COMMITTED' AND version = 1
                        AND created_at = transaction_timestamp() AND updated_at = created_at);
        CREATE POLICY managed_goals ON goals.goals TO buddy_workflow_worker
            USING (goals.managed_workflow(id));

        DO $enrollment$
        DECLARE relation regclass;
        BEGIN
            FOREACH relation IN ARRAY ARRAY[
                'plans.plan_revisions', 'tasks.tasks', 'tasks.task_dependencies',
                'tasks.strategy_selections', 'tasks.task_attempts', 'tasks.task_results',
                'owner_decisions.questions', 'notifier.outbox'
            ]::regclass[] LOOP
                EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', relation);
                EXECUTE format('CREATE POLICY gateway_access ON %s TO buddy_gateway USING (true)', relation);
                EXECUTE format(
                    'CREATE POLICY managed_records ON %s TO buddy_workflow_worker USING (goals.managed_workflow(goal_id))',
                    relation
                );
            END LOOP;
        END
        $enrollment$;

        CREATE POLICY bridge_read ON owner_decisions.questions FOR SELECT
            TO buddy_workflow_bridge_owner USING (true);

        -- Enrollment makes a goal visible to the trusted worker DB role, but
        -- only the exact acknowledged Temporal incarnation may run Activities.
        GRANT SELECT (delivered_at, run_id) ON workflow_bridge.deliveries TO buddy_goals_owner;
        CREATE FUNCTION goals.workflow_run(p_goal uuid) RETURNS text
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $run$
            SELECT d.run_id FROM workflow_bridge.deliveries d
            WHERE d.goal_id = p_goal AND d.signal_kind IS NULL
              AND d.delivered_at IS NOT NULL
        $run$;
        ALTER FUNCTION goals.workflow_run(uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.workflow_run(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION goals.workflow_run(uuid) TO buddy_workflow_worker;

        CREATE FUNCTION goals.request_cancel(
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
              AND EXISTS (SELECT 1 FROM workflow_bridge.deliveries d
                          WHERE d.goal_id = p_goal AND d.signal_kind IS NULL)
            FOR NO KEY UPDATE OF g;
            IF NOT FOUND OR p_expected_version < 1 THEN
                RETURN NULL;
            END IF;
            IF g_status = 'CANCEL_REQUESTED' AND p_expected_version = g_version - 1 THEN
                RETURN g_version;
            END IF;
            IF g_version <> p_expected_version OR g_status NOT IN
                ('COMMITTED', 'PLANNING', 'RUNNING', 'VERIFYING', 'WAITING_OWNER') THEN
                RETURN NULL;
            END IF;
            UPDATE goals.goals SET status = 'CANCEL_REQUESTED', version = g_version + 1
            WHERE id = p_goal;
            RETURN g_version + 1;
        END
        $cancel$;
        ALTER FUNCTION goals.request_cancel(uuid, uuid, uuid, integer) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.request_cancel(uuid, uuid, uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION goals.request_cancel(uuid, uuid, uuid, integer) TO buddy_gateway;

        CREATE FUNCTION workflow_bridge.enqueue(
            p_id uuid, p_goal_id uuid, p_kind text, p_subject_ref uuid, p_signal_kind text
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $enqueue$
        DECLARE
            prior record;
            g record;
            valid boolean := false;
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended('command:' || p_id::text, 0));
            SELECT c.kind, c.subject_ref, d.goal_id, d.signal_kind INTO prior
            FROM workflow_bridge.command_outbox c
            LEFT JOIN workflow_bridge.deliveries d ON d.command_id = c.id
            WHERE c.id = p_id;
            IF FOUND THEN
                IF prior.goal_id IS NULL OR
                    (prior.kind, prior.subject_ref, prior.goal_id, prior.signal_kind)
                    IS DISTINCT FROM (p_kind, p_subject_ref, p_goal_id, p_signal_kind) THEN
                    RAISE EXCEPTION 'COMMAND_CONFLICT' USING ERRCODE = '23505';
                END IF;
                RETURN p_id;
            END IF;

            SELECT goal.actor_id, goal.project_id, goal.status, goal.version, goal.created_at,
                   goal.xmin = pg_current_xact_id()::xid AS changed_here
            INTO g FROM goals.goals goal
            JOIN identity.memberships m ON (m.actor_id, m.project_id) = (goal.actor_id, goal.project_id)
            JOIN identity.identities i ON i.id = m.actor_id
            JOIN identity.projects p ON p.id = m.project_id
            WHERE goal.id = p_goal_id AND m.role = 'owner' AND m.active AND i.active AND p.active;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'COMMAND_SCOPE_REJECTED' USING ERRCODE = '23514';
            END IF;
            IF p_kind = 'workflow.start' AND p_signal_kind IS NULL THEN
                -- Require both new rows in this top-level commit. Never backfill
                -- older goals, even if clocks coincide or an API call is retried.
                valid := p_subject_ref = p_goal_id AND g.status = 'COMMITTED' AND g.version = 1
                    AND g.changed_here AND g.created_at = transaction_timestamp()
                    AND EXISTS (SELECT 1 FROM goals.commit_keys k WHERE k.goal_id = p_goal_id
                                AND k.actor_id = g.actor_id AND k.project_id = g.project_id
                                AND k.xmin = pg_current_xact_id()::xid);
            ELSIF p_kind = 'workflow.signal' AND EXISTS (
                SELECT 1 FROM workflow_bridge.deliveries d
                WHERE d.goal_id = p_goal_id AND d.signal_kind IS NULL
            ) THEN
                IF p_signal_kind = 'cancel' THEN
                    valid := p_subject_ref = p_goal_id AND g.status = 'CANCEL_REQUESTED'
                        AND g.changed_here;
                ELSIF p_signal_kind = 'answer' THEN
                    valid := g.status NOT IN ('CANCEL_REQUESTED', 'CANCELLED', 'FAILED',
                            'COMPLETED', 'PARTIAL', 'REQUIRES_REVIEW', 'UNCERTAIN')
                        AND EXISTS (
                            SELECT 1 FROM owner_decisions.answers a
                            JOIN owner_decisions.questions q ON q.id = a.question_id
                            WHERE a.id = p_subject_ref AND a.actor_id = g.actor_id
                              AND a.xmin = pg_current_xact_id()::xid
                              AND q.goal_id = p_goal_id AND q.project_id = g.project_id
                              AND (
                                (q.state = 'DECLINED' AND a.response_kind = 'decline')
                                OR (q.state = 'ANSWERED' AND a.response_kind = 'answer'
                                    AND q.kind = 'clarification')
                                OR (q.state = 'ANSWERED' AND a.response_kind = 'choice'
                                    AND q.choice_ids ? a.choice_id)
                              )
                        );
                END IF;
            END IF;
            IF valid IS NOT TRUE THEN
                RAISE EXCEPTION 'COMMAND_SCOPE_REJECTED' USING ERRCODE = '23514';
            END IF;

            INSERT INTO workflow_bridge.command_outbox (id, kind, subject_ref)
            VALUES (p_id, p_kind, p_subject_ref);
            INSERT INTO workflow_bridge.deliveries (command_id, goal_id, signal_kind)
            VALUES (p_id, p_goal_id, p_signal_kind);
            RETURN p_id;
        END
        $enqueue$;
        ALTER FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text)
            OWNER TO buddy_workflow_bridge_owner;
        REVOKE ALL ON FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION workflow_bridge.enqueue(uuid, uuid, text, uuid, text)
            TO buddy_gateway;
    """)
    op.execute("""
        GRANT SELECT (command_id) ON workflow_bridge.deliveries TO buddy_goals_owner;
        GRANT USAGE ON SCHEMA audit TO buddy_goals_owner;
        GRANT INSERT (trace_id, event, result, project_id, target_id)
            ON audit.audit_events TO buddy_goals_owner;

        CREATE FUNCTION workflow_bridge.review_candidates(p_after uuid, p_limit integer)
        RETURNS TABLE(goal_id uuid, run_id text, command_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $candidates$
            SELECT d.goal_id, d.run_id, d.command_id
            FROM workflow_bridge.deliveries d
            JOIN goals.goals g ON g.id = d.goal_id
            WHERE d.signal_kind IS NULL AND d.run_id IS NOT NULL AND d.delivered_at IS NOT NULL
              AND (p_after IS NULL OR d.goal_id > p_after)
              AND g.status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'PARTIAL', 'REQUIRES_REVIEW')
            ORDER BY d.goal_id
            LIMIT LEAST(GREATEST(COALESCE(p_limit, 0), 0), 16)
        $candidates$;
        ALTER FUNCTION workflow_bridge.review_candidates(uuid, integer) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION workflow_bridge.review_candidates(uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION workflow_bridge.review_candidates(uuid, integer)
            TO buddy_workflow_relay;

        CREATE FUNCTION workflow_bridge.require_review(
            p_goal uuid, p_run text, p_command uuid, p_reason text
        ) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $review$
        DECLARE
            scope_id uuid;
        BEGIN
            -- The trusted relay inspects this exact closed Temporal run before
            -- calling. This one-way transition never restarts or finishes work.
            IF p_reason IS NULL OR p_reason NOT IN ('UNCONFIRMED', 'FAILED', 'TIMED_OUT') THEN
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
        ALTER FUNCTION workflow_bridge.require_review(uuid, text, uuid, text) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION workflow_bridge.require_review(uuid, text, uuid, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION workflow_bridge.require_review(uuid, text, uuid, text)
            TO buddy_workflow_relay;
    """)


def downgrade() -> None:
    raise RuntimeError("P04 rollback preserves commands, outcomes, decisions and audit evidence")
