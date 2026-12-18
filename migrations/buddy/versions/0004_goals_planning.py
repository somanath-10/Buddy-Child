"""Add explicit goal commitment and scoped immutable plans."""

from alembic import op

revision = "0004_goals_planning"
down_revision = "0003_conversation_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE namespace text;
        BEGIN
            FOREACH namespace IN ARRAY ARRAY['goals', 'plans', 'tasks'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'buddy_' || namespace || '_owner') THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', 'buddy_' || namespace || '_owner');
                END IF;
                EXECUTE format('CREATE SCHEMA %I AUTHORIZATION %I', namespace, 'buddy_' || namespace || '_owner');
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO buddy_gateway', namespace);
            END LOOP;
        END
        $roles$;
        ALTER TABLE conversation.intent_drafts ADD CONSTRAINT draft_actor_scope
            UNIQUE (id, project_id, actor_id);

        ALTER TABLE conversation.intent_drafts DROP CONSTRAINT intent_drafts_status_check;
        ALTER TABLE conversation.intent_drafts ADD CONSTRAINT intent_drafts_status_check
            CHECK (status IN ('DRAFT', 'CLARIFY', 'COMMITTED'));

        CREATE TABLE goals.goals (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            draft_id uuid NOT NULL UNIQUE,
            draft_version integer NOT NULL CHECK (draft_version >= 1),
            draft_digest char(64) NOT NULL CHECK (draft_digest ~ '^[0-9a-f]{64}$'),
            source_suggestion_id uuid,
            source_ref uuid,
            intent text NOT NULL CHECK (intent IN ('review_repository', 'explain')),
            target text,
            criteria jsonb NOT NULL,
            constraints jsonb NOT NULL,
            status text NOT NULL CHECK (status = 'COMMITTED'),
            version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (id, project_id),
            UNIQUE (id, project_id, actor_id),
            CHECK ((source_suggestion_id IS NULL) = (source_ref IS NULL)),
            FOREIGN KEY (draft_id, project_id, actor_id)
                REFERENCES conversation.intent_drafts(id, project_id, actor_id),
            FOREIGN KEY (draft_id, project_id, source_suggestion_id)
                REFERENCES conversation.intent_drafts(id, project_id, source_suggestion_id),
            FOREIGN KEY (source_suggestion_id, project_id, source_ref)
                REFERENCES inbox.inbox_suggestions(id, project_id, source_ref)
        );
        CREATE INDEX goal_project_page ON goals.goals (project_id,id);
        CREATE TABLE goals.commit_keys (
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            idempotency_key varchar(128) NOT NULL,
            request_digest char(64) NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
            goal_id uuid NOT NULL,
            PRIMARY KEY (project_id, actor_id, idempotency_key),
            FOREIGN KEY (goal_id, project_id, actor_id) REFERENCES goals.goals(id, project_id, actor_id)
        );

        CREATE TABLE plans.plan_revisions (
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL CHECK (revision BETWEEN 1 AND 3),
            plan_hash text NOT NULL CHECK (plan_hash ~ '^[0-9a-f]{64}$'),
            scope_digest text NOT NULL CHECK (scope_digest ~ '^[0-9a-f]{64}$'),
            registry_manifest_id text NOT NULL,
            strategy_catalog_version integer NOT NULL CHECK (strategy_catalog_version >= 1),
            criteria_version integer NOT NULL CHECK (criteria_version >= 1),
            status text NOT NULL CHECK (status IN ('DRAFT', 'VALIDATED', 'ACTIVE', 'SUPERSEDED')),
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (goal_id, revision),
            UNIQUE (goal_id, project_id, revision),
            UNIQUE (goal_id, project_id, revision, registry_manifest_id,
                    strategy_catalog_version, scope_digest, criteria_version),
            FOREIGN KEY (goal_id, project_id) REFERENCES goals.goals(id, project_id)
        );
        CREATE TABLE tasks.tasks (
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            capability_id text NOT NULL,
            required boolean NOT NULL,
            status text NOT NULL DEFAULT 'PENDING' CHECK (status IN (
                'PENDING', 'READY', 'RUNNING', 'VERIFYING', 'COMPLETED', 'RETRY_WAIT',
                'WAITING_APPROVAL', 'WAITING_OWNER', 'DENIED', 'FAILED', 'EXPIRED',
                'CANCELLED', 'SKIPPED', 'REQUIRES_REVIEW', 'UNCERTAIN', 'CANCEL_REQUESTED'
            )),
            version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
            PRIMARY KEY (goal_id, revision, task_id),
            UNIQUE (goal_id, project_id, revision, task_id),
            UNIQUE (goal_id, project_id, revision, task_id, capability_id),
            FOREIGN KEY (goal_id, project_id, revision)
                REFERENCES plans.plan_revisions(goal_id, project_id, revision)
        );
        CREATE INDEX tasks_goal_state ON tasks.tasks (goal_id, revision, status);
        CREATE TABLE tasks.task_dependencies (
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            depends_on_task_id text NOT NULL,
            PRIMARY KEY (goal_id, revision, task_id, depends_on_task_id),
            CHECK (task_id <> depends_on_task_id),
            FOREIGN KEY (goal_id, project_id, revision, task_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id),
            FOREIGN KEY (goal_id, project_id, revision, depends_on_task_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id)
        );
        CREATE TABLE tasks.task_attempts (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            attempt_no integer NOT NULL CHECK (attempt_no >= 1),
            fence bigint NOT NULL CHECK (fence >= 1),
            status text NOT NULL,
            evidence_ref uuid,
            started_at timestamptz NOT NULL DEFAULT now(),
            ended_at timestamptz CHECK (ended_at >= started_at),
            UNIQUE (goal_id, revision, task_id, attempt_no),
            FOREIGN KEY (goal_id, project_id, revision, task_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id)
        );
        CREATE TABLE tasks.strategy_selections (
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            capability_id text NOT NULL,
            selection_id uuid NOT NULL UNIQUE,
            task_type text NOT NULL CHECK (task_type IN
                ('repository_review', 'backend_optimization', 'regression_test', 'patch_preparation')),
            strategy_id text NOT NULL CHECK (strategy_id IN
                ('inspect_first', 'test_first', 'baseline_first')),
            strategy_version integer NOT NULL CHECK (strategy_version BETWEEN 1 AND 100),
            selector_version integer NOT NULL CHECK (selector_version BETWEEN 1 AND 100),
            registry_manifest_id text NOT NULL,
            strategy_catalog_version integer NOT NULL CHECK (strategy_catalog_version BETWEEN 1 AND 100),
            agent_id varchar(100) NOT NULL CHECK (agent_id <> ''),
            agent_version varchar(100) NOT NULL CHECK (agent_version <> ''),
            agent_major_version integer NOT NULL CHECK (agent_major_version BETWEEN 1 AND 100),
            verification_rule_version integer NOT NULL CHECK (verification_rule_version BETWEEN 1 AND 100),
            complexity text NOT NULL CHECK (complexity IN ('low', 'medium', 'high')),
            environment text NOT NULL DEFAULT 'synthetic' CHECK (environment = 'synthetic'),
            scope_digest text NOT NULL,
            criteria_version integer NOT NULL CHECK (criteria_version BETWEEN 1 AND 100),
            selected_at timestamptz NOT NULL DEFAULT now(),
            logical_work_id uuid NOT NULL UNIQUE,
            PRIMARY KEY (goal_id, revision, task_id),
            FOREIGN KEY (goal_id, project_id, revision, registry_manifest_id,
                         strategy_catalog_version, scope_digest, criteria_version)
                REFERENCES plans.plan_revisions(goal_id, project_id, revision, registry_manifest_id,
                                                strategy_catalog_version, scope_digest, criteria_version),
            FOREIGN KEY (goal_id, project_id, revision, task_id, capability_id)
                REFERENCES tasks.tasks(goal_id, project_id, revision, task_id, capability_id)
        );
        ALTER TABLE goals.goals OWNER TO buddy_goals_owner;
        ALTER TABLE goals.commit_keys OWNER TO buddy_goals_owner;
        ALTER TABLE plans.plan_revisions OWNER TO buddy_plans_owner;
        ALTER TABLE tasks.strategy_selections OWNER TO buddy_tasks_owner;
        ALTER TABLE tasks.tasks OWNER TO buddy_tasks_owner;
        ALTER TABLE tasks.task_dependencies OWNER TO buddy_tasks_owner;
        ALTER TABLE tasks.task_attempts OWNER TO buddy_tasks_owner;
        GRANT SELECT, INSERT ON tasks.tasks, tasks.task_dependencies, tasks.strategy_selections TO buddy_gateway;
        GRANT SELECT ON tasks.task_attempts TO buddy_gateway;
        GRANT SELECT, INSERT ON goals.goals, goals.commit_keys,
            plans.plan_revisions TO buddy_gateway;

        ALTER TABLE audit.audit_events DROP CONSTRAINT audit_event_kind;
        ALTER TABLE audit.audit_events ADD CONSTRAINT audit_event_kind CHECK (
            event IN ('identity_denied', 'inbound_received', 'inbound_rejected', 'inbound_conflict',
                'inbox_reviewed', 'inbox_dismissed', 'review_denied', 'suggestion_created',
                'suggestion_accepted', 'suggestion_dismissed', 'conversation_created',
                'intent_draft_created', 'intent_draft_edited', 'goal_committed', 'goal_plan_validated')
        );
    """)


def downgrade() -> None:
    raise RuntimeError("P03 rollback preserves committed goals, plans and strategy history")
