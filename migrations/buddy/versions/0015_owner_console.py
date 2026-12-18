"""An exact-owner diagnostic audit projection; no raw audit or trace access."""

from alembic import op

revision = "0015_owner_console"
down_revision = "0014_durable_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        GRANT USAGE ON SCHEMA goals,identity TO buddy_audit_owner;
        GRANT SELECT (id,project_id,actor_id) ON goals.goals TO buddy_audit_owner;
        CREATE POLICY owner_console_audit_goal ON goals.goals
            FOR SELECT TO buddy_audit_owner USING (true);
        GRANT SELECT (id,active) ON identity.projects,identity.identities TO buddy_audit_owner;
        GRANT SELECT (actor_id,project_id,active,role) ON identity.memberships TO buddy_audit_owner;
        GRANT EXECUTE ON FUNCTION identity.active_owner(uuid,uuid) TO buddy_audit_owner;

        CREATE INDEX owner_console_audit_goal_events
            ON audit.audit_events(project_id,target_id,occurred_at DESC,id DESC)
            WHERE event IN ('goal_state_changed','goal_plan_validated','goal_replanned_fixture',
                            'goal_finalization_unconfirmed');

        CREATE FUNCTION audit.owner_goal_page(p_project uuid,p_actor uuid,p_after uuid,p_limit int)
        RETURNS TABLE(id uuid,goal_id uuid,event text,result text,occurred_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $body$
            WITH scoped AS (
                SELECT a.id,g.id AS goal_id,a.event,a.result,a.occurred_at
                FROM audit.audit_events a
                JOIN goals.goals g ON (g.project_id,g.id)=(a.project_id,a.target_id)
                WHERE (g.project_id,g.actor_id)=(p_project,p_actor)
                    AND (a.actor_id IS NULL OR a.actor_id=p_actor)
                    AND identity.active_owner(p_actor,p_project)
                    AND a.event IN ('goal_state_changed','goal_plan_validated',
                                    'goal_replanned_fixture','goal_finalization_unconfirmed')
                    AND p_limit BETWEEN 1 AND 101
            ), cursor_row AS (SELECT s.id,s.occurred_at FROM scoped s WHERE s.id=p_after)
            SELECT s.id,s.goal_id,s.event,s.result,s.occurred_at
            FROM scoped s
            WHERE p_after IS NULL OR EXISTS (
                SELECT FROM cursor_row c WHERE (s.occurred_at,s.id)<(c.occurred_at,c.id)
            )
            ORDER BY s.occurred_at DESC,s.id DESC LIMIT least(greatest(p_limit,0),101)
        $body$;
        ALTER FUNCTION audit.owner_goal_page(uuid,uuid,uuid,int) OWNER TO buddy_audit_owner;
        REVOKE ALL ON FUNCTION audit.owner_goal_page(uuid,uuid,uuid,int) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION audit.owner_goal_page(uuid,uuid,uuid,int) TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError("P12 rollback preserves audited owner and delivery state")
