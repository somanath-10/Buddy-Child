"""Append-only Tasks dispatch and evidence bindings for the isolated local fixture."""

from alembic import op

revision = "0007_runtime_evidence"
down_revision = "0006_policy_executor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE tasks.runtime_specs (
            attempt_id uuid PRIMARY KEY,
            goal_id uuid NOT NULL,
            project_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            logical_work_id uuid NOT NULL,
            spec_digest text NOT NULL UNIQUE CHECK (spec_digest ~ '^[0-9a-f]{64}$'),
            spec jsonb NOT NULL CHECK (jsonb_typeof(spec) = 'object'
                AND octet_length(spec::text) <= 8192),
            deadline timestamptz NOT NULL,
            issued_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK (deadline > issued_at AND deadline <= issued_at + interval '20 seconds'),
            UNIQUE (attempt_id, goal_id, spec_digest),
            FOREIGN KEY (attempt_id, goal_id, project_id, revision, task_id)
                REFERENCES tasks.task_attempts(id, goal_id, project_id, revision, task_id),
            FOREIGN KEY (logical_work_id, goal_id, project_id, revision, task_id)
                REFERENCES tasks.strategy_selections(logical_work_id, goal_id, project_id,
                                                    revision, task_id)
        );
        ALTER TABLE tasks.runtime_specs OWNER TO buddy_tasks_owner;

        -- An attempt can have exactly one accepted independent check. No raw fixture
        -- bytes, model output, instructions, launcher handles or credentials belong here.
        CREATE TABLE tasks.runtime_evidence (
            result_id uuid PRIMARY KEY,
            attempt_id uuid NOT NULL UNIQUE,
            goal_id uuid NOT NULL,
            spec_digest text NOT NULL,
            input_digest text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
            output_digest text NOT NULL CHECK (output_digest ~ '^[0-9a-f]{64}$'),
            patch_digest text NOT NULL CHECK (patch_digest ~ '^[0-9a-f]{64}$'),
            image_digest text NOT NULL CHECK (image_digest ~ '^[0-9a-f]{64}$'),
            environment_digest text NOT NULL CHECK (environment_digest ~ '^[0-9a-f]{64}$'),
            baseline_exit_code integer NOT NULL CHECK (baseline_exit_code = 1),
            post_exit_code integer NOT NULL CHECK (post_exit_code = 0),
            turns integer NOT NULL CHECK (turns > 0),
            verified_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            FOREIGN KEY (result_id, attempt_id) REFERENCES tasks.task_results(id, attempt_id),
            FOREIGN KEY (attempt_id, goal_id, spec_digest)
                REFERENCES tasks.runtime_specs(attempt_id, goal_id, spec_digest)
        );
        ALTER TABLE tasks.runtime_evidence OWNER TO buddy_tasks_owner;

        ALTER TABLE tasks.runtime_specs ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tasks.runtime_evidence ENABLE ROW LEVEL SECURITY;
        CREATE POLICY managed_dispatch ON tasks.runtime_specs TO buddy_workflow_worker
            USING (goals.managed_workflow(goal_id));
        CREATE POLICY managed_evidence ON tasks.runtime_evidence TO buddy_workflow_worker
            USING (goals.managed_workflow(goal_id));
        REVOKE ALL ON tasks.runtime_specs, tasks.runtime_evidence FROM PUBLIC;
        GRANT SELECT ON tasks.runtime_specs, tasks.runtime_evidence TO buddy_workflow_worker;
        GRANT INSERT (attempt_id, goal_id, project_id, revision, task_id, logical_work_id,
                      spec_digest, spec, deadline) ON tasks.runtime_specs TO buddy_workflow_worker;
        GRANT INSERT (result_id, attempt_id, goal_id, spec_digest, input_digest, output_digest,
                      patch_digest, image_digest, environment_digest, baseline_exit_code,
                      post_exit_code, turns) ON tasks.runtime_evidence TO buddy_workflow_worker;
    """)


def downgrade() -> None:
    raise RuntimeError("P06 rollback retains dispatch bindings and independent evidence")
