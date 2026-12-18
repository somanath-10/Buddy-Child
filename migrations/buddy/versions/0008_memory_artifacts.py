"""Scoped, versioned memory and pinned artifact evidence. Never enroll prior goals."""

from alembic import op

revision = "0008_memory_artifacts"
down_revision = "0007_runtime_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        DECLARE namespace text;
        BEGIN
            FOREACH namespace IN ARRAY ARRAY['memory', 'artifacts'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'buddy_' || namespace || '_owner') THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN', 'buddy_' || namespace || '_owner');
                END IF;
                EXECUTE format('CREATE SCHEMA %I AUTHORIZATION %I', namespace, 'buddy_' || namespace || '_owner');
                EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC', namespace);
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO buddy_gateway, buddy_workflow_worker', namespace);
            END LOOP;
        END
        $roles$;

        ALTER TABLE inbox.inbound_events DROP CONSTRAINT inbound_events_channel_check;
        ALTER TABLE inbox.inbound_events ADD CONSTRAINT inbound_events_channel_check
            CHECK (channel IN ('webhook', 'email', 'messaging', 'issue'));
        ALTER TABLE inbox.inbound_events ADD CONSTRAINT fixture_issue_only CHECK (
            channel <> 'issue' OR (
                provider='fixture-github' AND attachment_count=0
                AND right(source_account,37) = ':' || project_id::text
                AND external_event_id ~ '^issue:[1-9][0-9]*$'
            )
        );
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
                'action_reconciled', 'action_review', 'source_write_denied',
                'memory_created', 'memory_updated', 'memory_deleted', 'memory_expired',
                'artifact_staged', 'artifact_ready', 'artifact_linked', 'artifact_read',
                'artifact_held', 'artifact_deleting', 'artifact_deleted')
        );

        -- The two trusted services already have the underlying column grants.
        -- No elevation: request actor/project authentication remains with their ports.
        CREATE FUNCTION identity.active_owner(p_actor uuid, p_project uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog AS $$
            SELECT EXISTS (
                SELECT FROM identity.memberships m
                JOIN identity.identities i ON i.id=m.actor_id
                JOIN identity.projects p ON p.id=m.project_id
                WHERE m.actor_id=p_actor AND m.project_id=p_project AND m.role='owner'
                  AND m.active AND i.active AND p.active
            )
        $$;
        ALTER FUNCTION identity.active_owner(uuid,uuid) OWNER TO buddy_identity_owner;
        REVOKE ALL ON FUNCTION identity.active_owner(uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION identity.active_owner(uuid,uuid)
            TO buddy_gateway, buddy_workflow_worker;
    """)
    _memory()
    _artifacts()
    _planning()
    _retry_review()


def _memory() -> None:
    op.execute("""
        CREATE TABLE memory.facts (
            id uuid NOT NULL,
            actor_id uuid NOT NULL,
            project_id uuid NOT NULL,
            version integer NOT NULL CHECK (version >= 1),
            kind text NOT NULL CHECK (kind IN ('instruction','fact','document')),
            topic text NOT NULL CHECK (length(topic) BETWEEN 1 AND 64),
            content text CHECK (length(content) BETWEEN 1 AND 2048),
            source_ref uuid NOT NULL,
            trust text NOT NULL CHECK (trust IN ('owner_confirmed','untrusted')),
            sensitivity text NOT NULL CHECK (sensitivity IN ('internal','private')),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            expires_at timestamptz NOT NULL,
            retain_until timestamptz NOT NULL CHECK (retain_until >= expires_at),
            superseded_at timestamptz,
            deleted_at timestamptz,
            PRIMARY KEY (id,version),
            FOREIGN KEY (actor_id,project_id) REFERENCES identity.memberships(actor_id,project_id),
            CHECK ((kind='instruction') = (trust='owner_confirmed')),
            CHECK ((content IS NULL) = (deleted_at IS NOT NULL))
        );
        ALTER TABLE memory.facts OWNER TO buddy_memory_owner;
        CREATE UNIQUE INDEX fact_current ON memory.facts (id) WHERE superseded_at IS NULL;
        CREATE INDEX fact_scope ON memory.facts (actor_id,project_id,id,version);
        CREATE INDEX fact_retention ON memory.facts (actor_id,project_id,retain_until)
            WHERE deleted_at IS NULL;
        ALTER TABLE memory.facts ENABLE ROW LEVEL SECURITY;
        CREATE POLICY active_facts ON memory.facts TO buddy_gateway
            USING (identity.active_owner(actor_id,project_id));
        CREATE POLICY current_context ON memory.facts FOR SELECT TO buddy_workflow_worker
            USING (identity.active_owner(actor_id,project_id) AND superseded_at IS NULL
                   AND deleted_at IS NULL AND expires_at>statement_timestamp());
        REVOKE ALL ON memory.facts FROM PUBLIC;
        GRANT SELECT ON memory.facts TO buddy_gateway, buddy_workflow_worker;
        GRANT INSERT (id,actor_id,project_id,version,kind,topic,content,source_ref,trust,
                      sensitivity,expires_at,retain_until) ON memory.facts TO buddy_gateway;
        GRANT UPDATE (superseded_at,content,deleted_at) ON memory.facts TO buddy_gateway;

        CREATE FUNCTION memory.guard_version() RETURNS trigger LANGUAGE plpgsql
        SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.version > 1 AND NOT EXISTS (
                    SELECT FROM memory.facts f
                    WHERE f.id=NEW.id AND f.version=NEW.version-1 AND f.deleted_at IS NULL
                      AND f.superseded_at IS NOT NULL AND f.project_id=NEW.project_id
                      AND f.actor_id=NEW.actor_id AND f.kind=NEW.kind AND f.topic=NEW.topic
                      AND f.trust=NEW.trust
                ) THEN
                    RAISE check_violation USING MESSAGE='invalid fact lineage';
                END IF;
            ELSIF OLD.deleted_at IS NOT NULL
               OR (OLD.superseded_at IS NOT NULL AND NEW.superseded_at IS DISTINCT FROM OLD.superseded_at)
               OR (NEW.content IS DISTINCT FROM OLD.content AND NEW.content IS NOT NULL) THEN
                RAISE check_violation USING MESSAGE='immutable fact revision';
            END IF;
            RETURN NEW;
        END $$;
        ALTER FUNCTION memory.guard_version() OWNER TO buddy_memory_owner;
        REVOKE ALL ON FUNCTION memory.guard_version() FROM PUBLIC;
        CREATE TRIGGER guard_version BEFORE INSERT OR UPDATE ON memory.facts
            FOR EACH ROW EXECUTE FUNCTION memory.guard_version();
    """)


def _artifacts() -> None:
    op.execute("""
        CREATE TABLE artifacts.artifacts (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            byte_size integer NOT NULL CHECK (byte_size BETWEEN 1 AND 1048576),
            media_type text NOT NULL CHECK (media_type IN
                ('application/octet-stream','text/x-diff','application/json','text/plain')),
            object_ref text NOT NULL UNIQUE CHECK (object_ref=sha256 || '-' || replace(id::text,'-','')),
            backend_mode text NOT NULL CHECK (backend_mode IN ('managed_key','fixture_simulated')),
            mode text CHECK (mode=backend_mode),
            key_ref text CHECK (key_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            state text NOT NULL DEFAULT 'staged' CHECK (state IN ('staged','ready','deleting','deleted')),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            retain_until timestamptz NOT NULL,
            deleted_at timestamptz,
            FOREIGN KEY (actor_id,project_id) REFERENCES identity.memberships(actor_id,project_id),
            UNIQUE (id,project_id,actor_id,sha256,state),
            UNIQUE (id,project_id,actor_id,state),
            UNIQUE (id,project_id,actor_id,sha256),
            CHECK ((mode IS NULL) = (key_ref IS NULL)),
            CHECK (state <> 'staged' OR mode IS NULL),
            CHECK (state <> 'ready' OR mode IS NOT NULL),
            CHECK ((state='deleted') = (deleted_at IS NOT NULL))
        );
        ALTER TABLE artifacts.artifacts OWNER TO buddy_artifacts_owner;
        CREATE INDEX artifact_retention ON artifacts.artifacts
            (actor_id,project_id,state,retain_until,updated_at) WHERE state <> 'deleted';

        -- A pinned 'ready' FK prevents even simultaneous retention jobs and link
        -- writers from retiring evidence. No caller can release a hold in P07.
        CREATE TABLE artifacts.holds (
            artifact_id uuid NOT NULL,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            reason text NOT NULL CHECK (reason IN ('audit','verification')),
            required_state text GENERATED ALWAYS AS ('ready'::text) STORED,
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY (artifact_id,reason),
            FOREIGN KEY (artifact_id,project_id,actor_id,required_state)
                REFERENCES artifacts.artifacts(id,project_id,actor_id,state)
        );
        ALTER TABLE artifacts.holds OWNER TO buddy_artifacts_owner;
        CREATE TABLE artifacts.links (
            artifact_id uuid NOT NULL,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            sha256 text NOT NULL,
            goal_id uuid NOT NULL,
            revision integer NOT NULL,
            task_id text NOT NULL,
            attempt_id uuid NOT NULL,
            outcome_id uuid NOT NULL,
            action_id uuid,
            link_type text NOT NULL CHECK (link_type IN ('GOAL','TASK','ATTEMPT','ACTION','OUTCOME')),
            role text NOT NULL CHECK (role IN ('diff','evidence')),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            required_state text GENERATED ALWAYS AS ('ready'::text) STORED,
            primary_link text GENERATED ALWAYS AS ('OUTCOME'::text) STORED,
            PRIMARY KEY (artifact_id,link_type),
            UNIQUE (attempt_id,role,link_type),
            UNIQUE (artifact_id,link_type,attempt_id,role),
            FOREIGN KEY (artifact_id,primary_link,attempt_id,role)
                REFERENCES artifacts.links(artifact_id,link_type,attempt_id,role),
            UNIQUE (action_id),
            CHECK ((link_type='ACTION') = (action_id IS NOT NULL)),
            FOREIGN KEY (artifact_id,project_id,actor_id,sha256,required_state)
                REFERENCES artifacts.artifacts(id,project_id,actor_id,sha256,state),
            FOREIGN KEY (goal_id,project_id,actor_id)
                REFERENCES goals.goals(id,project_id,actor_id),
            FOREIGN KEY (attempt_id,goal_id,project_id,revision,task_id)
                REFERENCES tasks.task_attempts(id,goal_id,project_id,revision,task_id),
            FOREIGN KEY (outcome_id,attempt_id) REFERENCES tasks.task_results(id,attempt_id),
            FOREIGN KEY (action_id,goal_id,project_id)
                REFERENCES policy.action_proposals(id,goal_id,project_id)
        );
        ALTER TABLE artifacts.links OWNER TO buddy_artifacts_owner;
        CREATE INDEX artifact_subject ON artifacts.links (project_id,actor_id,goal_id,revision,task_id);
        CREATE TABLE artifacts.catalog_entries (
            artifact_id uuid PRIMARY KEY,
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            sha256 text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('package','tool')),
            catalog_id text NOT NULL CHECK (catalog_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            namespace text NOT NULL CHECK (namespace ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            name text NOT NULL CHECK (name ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            version text NOT NULL CHECK (version ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            FOREIGN KEY (artifact_id,project_id,actor_id,sha256)
                REFERENCES artifacts.artifacts(id,project_id,actor_id,sha256)
        );
        ALTER TABLE artifacts.catalog_entries OWNER TO buddy_artifacts_owner;

        DO $permissions$
        DECLARE relation regclass;
        BEGIN
            FOREACH relation IN ARRAY ARRAY[
                'artifacts.artifacts'::regclass, 'artifacts.links'::regclass,
                'artifacts.holds'::regclass, 'artifacts.catalog_entries'::regclass
            ] LOOP
                EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY',relation);
                EXECUTE format('CREATE POLICY current_owner ON %s TO buddy_gateway, buddy_workflow_worker
                    USING (identity.active_owner(actor_id,project_id))',relation);
                EXECUTE format('REVOKE ALL ON %s FROM PUBLIC',relation);
                EXECUTE format('GRANT SELECT ON %s TO buddy_workflow_worker',relation);
            END LOOP;
        END
        $permissions$;
        GRANT SELECT ON artifacts.artifacts, artifacts.links, artifacts.catalog_entries TO buddy_gateway;
        CREATE POLICY readable_artifacts ON artifacts.artifacts AS RESTRICTIVE
            FOR SELECT TO buddy_gateway USING (state='ready' AND retain_until>statement_timestamp());
        CREATE POLICY readable_links ON artifacts.links AS RESTRICTIVE
            FOR SELECT TO buddy_gateway USING (
                EXISTS (SELECT FROM artifacts.artifacts a WHERE a.id=links.artifact_id)
            );
        CREATE POLICY readable_catalog ON artifacts.catalog_entries AS RESTRICTIVE
            FOR SELECT TO buddy_gateway USING (
                EXISTS (SELECT FROM artifacts.artifacts a WHERE a.id=catalog_entries.artifact_id)
            );
        GRANT INSERT (id,project_id,actor_id,sha256,byte_size,media_type,object_ref,retain_until,state,backend_mode),
              UPDATE (state,mode,key_ref,deleted_at) ON artifacts.artifacts TO buddy_workflow_worker;
        GRANT INSERT (artifact_id,project_id,actor_id,reason) ON artifacts.holds TO buddy_workflow_worker;
        GRANT INSERT (artifact_id,project_id,actor_id,sha256,goal_id,revision,task_id,
                      attempt_id,outcome_id,action_id,link_type,role) ON artifacts.links TO buddy_workflow_worker;
        GRANT INSERT (artifact_id,project_id,actor_id,sha256,kind,catalog_id,namespace,name,version)
              ON artifacts.catalog_entries TO buddy_workflow_worker;

        CREATE FUNCTION artifacts.guard_lifecycle() RETURNS trigger LANGUAGE plpgsql
        SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.state <> 'staged' THEN
                    RAISE check_violation USING MESSAGE='must stage first';
                END IF;
            ELSIF OLD.state='staged' AND NEW.state='ready' AND OLD.retain_until>statement_timestamp()
               AND OLD.updated_at>statement_timestamp()-interval '15 minutes' THEN
                -- Mode and key reference are attested exactly once.
                NULL;
            ELSIF (NEW.mode,NEW.key_ref) IS DISTINCT FROM (OLD.mode,OLD.key_ref)
               OR NOT (
                    (OLD.state='staged' AND NEW.state='deleting'
                        AND OLD.updated_at <= statement_timestamp()-interval '15 minutes')
                 OR (OLD.state='ready' AND NEW.state='deleting' AND OLD.retain_until<=statement_timestamp())
                 OR (OLD.state='deleting' AND NEW.state='deleted')
               ) THEN
                RAISE check_violation USING MESSAGE='invalid artifact transition';
            END IF;
            NEW.updated_at := statement_timestamp();
            RETURN NEW;
        END $$;
        ALTER FUNCTION artifacts.guard_lifecycle() OWNER TO buddy_artifacts_owner;
        REVOKE ALL ON FUNCTION artifacts.guard_lifecycle() FROM PUBLIC;
        CREATE TRIGGER guard_lifecycle BEFORE INSERT OR UPDATE OF state,mode,key_ref,deleted_at
            ON artifacts.artifacts FOR EACH ROW EXECUTE FUNCTION artifacts.guard_lifecycle();
    """)
    _evidence_links()


def _evidence_links() -> None:
    op.execute("""
        -- Execute as the worker: existing managed-goal row policies still apply.
        -- No access to Tasks' private evidence is granted to the gateway.
        CREATE FUNCTION artifacts.guard_link() RETURNS trigger LANGUAGE plpgsql
        SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM artifacts.artifacts b
                JOIN tasks.task_results r ON r.id=NEW.outcome_id AND r.attempt_id=NEW.attempt_id
                  AND r.goal_id=NEW.goal_id AND r.project_id=NEW.project_id
                  AND r.revision=NEW.revision AND r.task_id=NEW.task_id
                JOIN tasks.task_attempts a ON a.id=r.attempt_id AND a.evidence_ref=r.id
                JOIN tasks.tasks t ON t.goal_id=a.goal_id AND t.revision=a.revision
                  AND t.task_id=a.task_id AND t.fence=a.fence
                WHERE b.id=NEW.artifact_id AND b.state='ready' AND b.sha256=NEW.sha256
                  AND b.actor_id=NEW.actor_id AND b.project_id=NEW.project_id
                  AND b.retain_until>statement_timestamp()
                  AND NOT EXISTS (
                      SELECT FROM goals.context_requirements c
                      WHERE c.goal_id=NEW.goal_id AND c.backend_mode<>b.backend_mode
                  )
                  AND r.verified AND r.valid_until>statement_timestamp()
                  AND a.status IN ('COMPLETED','REUSED') AND t.status='COMPLETED'
                  AND (
                    (NEW.role='diff' AND b.media_type='text/x-diff' AND EXISTS (
                        SELECT FROM tasks.runtime_evidence e
                        WHERE e.result_id=r.id AND e.attempt_id=a.id
                          AND e.goal_id=r.goal_id AND e.patch_digest=NEW.sha256
                    ))
                    OR (NEW.role='evidence' AND b.media_type='application/json'
                        AND r.evidence_digest::text=NEW.sha256)
                  )
            ) THEN
                RAISE check_violation USING MESSAGE='verified artifact lineage required';
            END IF;
            IF NEW.action_id IS NOT NULL AND NOT EXISTS (
                SELECT FROM policy.action_proposals p
                WHERE p.id=NEW.action_id AND p.goal_id=NEW.goal_id
                  AND p.actor_id=NEW.actor_id AND p.project_id=NEW.project_id
                  AND p.task_id=NEW.task_id AND p.plan_revision=NEW.revision
                  AND p.action_hash=encode(sha256(convert_to(p.canonical_json,'UTF8')),'hex')
                  AND p.canonical_json::jsonb = jsonb_build_object(
                      'schema_version',2,'action_id',p.id,'goal_id',p.goal_id,
                      'project_id',p.project_id,'actor_scope_id',p.actor_id,
                      'task_id',p.task_id,'plan_revision',p.plan_revision,
                      'payload',jsonb_build_object('operation','fake_publish',
                          'target_id',p.target_id,'artifact_sha256',NEW.sha256))
                  AND NEW.role='evidence'
            ) THEN
                RAISE check_violation USING MESSAGE='exact action artifact required';
            END IF;
            RETURN NEW;
        END $$;
        ALTER FUNCTION artifacts.guard_link() OWNER TO buddy_artifacts_owner;
        REVOKE ALL ON FUNCTION artifacts.guard_link() FROM PUBLIC;
        CREATE TRIGGER guard_link BEFORE INSERT ON artifacts.links
            FOR EACH ROW EXECUTE FUNCTION artifacts.guard_link();
        CREATE POLICY checked_catalog ON artifacts.catalog_entries AS RESTRICTIVE
            FOR INSERT TO buddy_workflow_worker WITH CHECK (
                EXISTS (SELECT FROM artifacts.artifacts a
                        WHERE a.id=artifact_id AND a.state='ready'
                          AND a.media_type='application/octet-stream')
            );
    """)


def _planning() -> None:
    op.execute("""
        -- A resumed worker may not silently ignore the scoped-context requirement.
        CREATE TABLE goals.context_requirements (
            goal_id uuid PRIMARY KEY REFERENCES goals.goals(id),
            backend_mode text NOT NULL CHECK (backend_mode IN ('fixture_simulated','managed_key'))
        );
        ALTER TABLE goals.context_requirements OWNER TO buddy_goals_owner;
        ALTER TABLE goals.context_requirements ENABLE ROW LEVEL SECURITY;
        CREATE POLICY read_context_requirement ON goals.context_requirements FOR SELECT
            TO buddy_workflow_worker USING (goals.managed_workflow(goal_id));
        CREATE POLICY pin_context_requirement ON goals.context_requirements FOR INSERT
            TO buddy_workflow_worker WITH CHECK (
                EXISTS (SELECT FROM goals.goals g WHERE g.id=context_requirements.goal_id
                          AND g.status='COMMITTED' AND identity.active_owner(g.actor_id,g.project_id))
                AND NOT EXISTS (SELECT FROM plans.plan_revisions r
                                WHERE r.goal_id=context_requirements.goal_id)
            );
        REVOKE ALL ON goals.context_requirements FROM PUBLIC;
        GRANT SELECT, INSERT (goal_id,backend_mode) ON goals.context_requirements TO buddy_workflow_worker;

        ALTER TABLE plans.plan_revisions ADD UNIQUE (goal_id,project_id,revision,plan_hash);
        CREATE TABLE plans.context_bindings (
            goal_id uuid NOT NULL REFERENCES goals.context_requirements(goal_id),
            project_id uuid NOT NULL,
            actor_id uuid NOT NULL,
            revision integer NOT NULL,
            plan_hash text NOT NULL,
            context_digest text NOT NULL CHECK (context_digest ~ '^[0-9a-f]{64}$'),
            refs jsonb NOT NULL CHECK (jsonb_typeof(refs)='array' AND jsonb_array_length(refs)<=128),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY (goal_id,revision),
            FOREIGN KEY (goal_id,project_id,actor_id) REFERENCES goals.goals(id,project_id,actor_id),
            FOREIGN KEY (goal_id,project_id,revision,plan_hash)
                REFERENCES plans.plan_revisions(goal_id,project_id,revision,plan_hash)
        );
        ALTER TABLE plans.context_bindings OWNER TO buddy_plans_owner;
        ALTER TABLE plans.context_bindings ENABLE ROW LEVEL SECURITY;
        CREATE POLICY managed_context ON plans.context_bindings TO buddy_workflow_worker
            USING (goals.managed_workflow(goal_id) AND identity.active_owner(actor_id,project_id));
        CREATE POLICY checked_refs ON plans.context_bindings AS RESTRICTIVE
            FOR INSERT TO buddy_workflow_worker WITH CHECK (
                NOT EXISTS (
                    SELECT FROM jsonb_array_elements_text(refs) AS e(ref)
                    WHERE NOT EXISTS (
                        SELECT FROM memory.facts f
                        WHERE f.actor_id=context_bindings.actor_id AND f.project_id=context_bindings.project_id
                          AND f.id::text || ':' || f.version::text=e.ref AND f.deleted_at IS NULL
                          AND f.superseded_at IS NULL AND f.expires_at>statement_timestamp()
                    )
                )
            );
        REVOKE ALL ON plans.context_bindings FROM PUBLIC;
        GRANT SELECT, INSERT (goal_id,project_id,actor_id,revision,plan_hash,context_digest,refs)
            ON plans.context_bindings TO buddy_workflow_worker;
    """)


def _retry_review() -> None:
    op.execute("""
        -- Policy consumes one scope-bound bit, not Goals rows or the backend pin.
        CREATE FUNCTION goals.retry_review_ready(p_goal uuid) RETURNS boolean
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog AS $ready$
            SELECT EXISTS (
                SELECT FROM goals.goals g WHERE g.id=p_goal AND (
                    g.status='WAITING_OWNER' OR NOT EXISTS (
                        SELECT FROM goals.context_requirements c WHERE c.goal_id=g.id
                    )
                )
            )
        $ready$;
        ALTER FUNCTION goals.retry_review_ready(uuid) OWNER TO buddy_goals_owner;
        REVOKE ALL ON FUNCTION goals.retry_review_ready(uuid) FROM PUBLIC;
        GRANT USAGE ON SCHEMA goals TO buddy_policy_owner;
        GRANT EXECUTE ON FUNCTION goals.retry_review_ready(uuid) TO buddy_policy_owner;

        -- Workflow may discover eligibility to move a goal into its owner wait.
        -- This has the exact checks of the 0006 retry eligibility function.
        CREATE FUNCTION policy.can_reopen_retry(p_action uuid, p_version integer)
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
        ALTER FUNCTION policy.can_reopen_retry(uuid, integer) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION policy.can_reopen_retry(uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.can_reopen_retry(uuid, integer)
            TO buddy_workflow_worker;

        -- Keep the original identity and grants so existing approval triggers
        -- cannot continue to invoke an older function after a migration.
        CREATE OR REPLACE FUNCTION policy.retry_allowed(p_action uuid, p_version integer)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog AS $retry$
            SELECT policy.can_reopen_retry(p_action,p_version) AND EXISTS (
                SELECT FROM policy.action_proposals p WHERE p.id=p_action
                    AND goals.retry_review_ready(p.goal_id)
            )
        $retry$;
    """)


def downgrade() -> None:
    raise RuntimeError("P07 rollback retains context pins, scoped facts and artifact evidence")
