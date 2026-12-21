"""Durably claim model work for one workflow goal revision."""

from alembic import op

revision = "0021_plan_generation_claims"
down_revision = "0020_active_goal_admission"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE plans.generation_claims (
            project_id uuid NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL CHECK (revision BETWEEN 1 AND 3),
            input_digest text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
            shadow_as_of timestamptz,
            canonical_plan text CHECK (octet_length(canonical_plan) BETWEEN 2 AND 32768),
            failure_code text CHECK (failure_code ~ '^[A-Z_]{1,64}$'),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (goal_id, revision),
            FOREIGN KEY (goal_id, project_id) REFERENCES goals.goals(id, project_id),
            CHECK (canonical_plan IS NULL OR failure_code IS NULL)
        );
        ALTER TABLE plans.generation_claims OWNER TO buddy_plans_owner;
        GRANT SELECT, INSERT (project_id,goal_id,revision,input_digest,shadow_as_of),
            UPDATE (canonical_plan,failure_code) ON plans.generation_claims TO buddy_workflow_worker;
    """)


def downgrade() -> None:
    raise RuntimeError("Preserve plan generation claims during rollback to avoid duplicate work")
