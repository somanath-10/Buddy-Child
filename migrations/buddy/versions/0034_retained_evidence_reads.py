"""Held or linked artifacts stay readable while the hold or link lasts (E-M7).

Objects only, reversible. Before this migration, a hold or an evidence link kept an
artifact's bytes from being deleted, but the gateway's row policy still hid the artifact
once its 30-day `retain_until` had passed, so kept evidence could no longer be opened.
The owner chose to keep such an artifact readable for as long as a hold or link
exists. An artifact with neither (for example an unheld catalog record)
still becomes unreadable at `retain_until`, as before.

`artifacts.retained_evidence` runs as the table owner, so neither caller needs a grant
on `artifacts.holds`, and the gateway policy on `artifacts.artifacts` does not recurse
through the gateway policy on `artifacts.links`. It answers one boolean for one exact
artifact, actor and project, never a row.

Because a hold now keeps an artifact readable, the `guard_hold` trigger refuses a new hold on
an artifact whose deadline has passed unless a hold or link already keeps it, so a hold
cannot revive an expired artifact.
"""

from alembic import op

revision = "0034_retained_evidence_reads"
down_revision = "0032_claim_row_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION artifacts.retained_evidence(p_artifact uuid, p_actor uuid, p_project uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT EXISTS (
                       SELECT FROM artifacts.holds h
                        WHERE h.artifact_id=p_artifact AND h.actor_id=p_actor
                          AND h.project_id=p_project)
                OR EXISTS (
                       SELECT FROM artifacts.links l
                        WHERE l.artifact_id=p_artifact AND l.actor_id=p_actor
                          AND l.project_id=p_project)
        $$;
        ALTER FUNCTION artifacts.retained_evidence(uuid,uuid,uuid) OWNER TO buddy_artifacts_owner;
        REVOKE ALL ON FUNCTION artifacts.retained_evidence(uuid,uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION artifacts.retained_evidence(uuid,uuid,uuid)
            TO buddy_gateway, buddy_workflow_worker;

        ALTER POLICY readable_artifacts ON artifacts.artifacts USING (
            state='ready' AND (
                retain_until>statement_timestamp()
                OR artifacts.retained_evidence(id,actor_id,project_id)
            )
        );

        -- A hold now keeps an artifact readable, so it must not revive one that has
        -- already expired unkept. A hold is accepted before the deadline, or later only
        -- on an artifact that a hold or link already keeps.
        CREATE FUNCTION artifacts.guard_hold() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM artifacts.artifacts a
                 WHERE a.id=NEW.artifact_id AND a.actor_id=NEW.actor_id
                   AND a.project_id=NEW.project_id AND a.state='ready'
                   AND (a.retain_until>statement_timestamp()
                        OR artifacts.retained_evidence(a.id,a.actor_id,a.project_id))
            ) THEN
                RAISE check_violation USING MESSAGE='expired artifact cannot be held';
            END IF;
            RETURN NEW;
        END $$;
        ALTER FUNCTION artifacts.guard_hold() OWNER TO buddy_artifacts_owner;
        REVOKE ALL ON FUNCTION artifacts.guard_hold() FROM PUBLIC;
        CREATE TRIGGER guard_hold BEFORE INSERT ON artifacts.holds
            FOR EACH ROW EXECUTE FUNCTION artifacts.guard_hold();
    """)


def downgrade() -> None:
    # Drops the hold guard, restores the 0008 policy and drops the new function.
    # No records are touched.
    op.execute("""
        DROP TRIGGER guard_hold ON artifacts.holds;
        DROP FUNCTION artifacts.guard_hold();
        ALTER POLICY readable_artifacts ON artifacts.artifacts
            USING (state='ready' AND retain_until>statement_timestamp());
        DROP FUNCTION artifacts.retained_evidence(uuid,uuid,uuid);
    """)
