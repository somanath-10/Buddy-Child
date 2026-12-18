"""Two independently authorized synthetic Git actions, receipts and verification lineage."""

from alembic import op

revision = "0009_github_publication"
down_revision = "0008_memory_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _roles()
    _enrollment()
    _links()
    _proof()
    _dispatch()
    _outcomes()


def _roles() -> None:
    op.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_fake_reader') THEN
                CREATE ROLE buddy_fake_reader NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_verification_owner') THEN
                CREATE ROLE buddy_verification_owner NOLOGIN;
            END IF;
            ALTER ROLE buddy_fake_reader LOGIN;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_fake_reader',current_database());
        END $roles$;
        CREATE SCHEMA verification AUTHORIZATION buddy_verification_owner;
        REVOKE ALL ON SCHEMA verification FROM PUBLIC;
        GRANT USAGE ON SCHEMA verification TO buddy_workflow_worker, buddy_gateway;
        GRANT USAGE ON SCHEMA fake_provider TO buddy_fake_reader;

        -- Separate provider transaction, independent of operational FKs. The
        -- synthetic writer cannot change a base, overwrite a branch or edit a PR.
        CREATE TABLE fake_provider.github_bases (
            installation_id text NOT NULL CHECK (installation_id='installation-a'),
            repository_id text NOT NULL CHECK (repository_id='demo-a'),
            base_sha text NOT NULL CHECK (base_sha ~ '^[0-9a-f]{40}$'),
            PRIMARY KEY (installation_id,repository_id)
        );
        ALTER TABLE fake_provider.github_bases OWNER TO buddy_fake_provider_owner;
        INSERT INTO fake_provider.github_bases VALUES
            ('installation-a','demo-a','df57df3cd64ab46a1a3507ad0b58cf18271a6944');
        CREATE TABLE fake_provider.github_effects (
            action_id uuid PRIMARY KEY,
            target_key text NOT NULL UNIQUE,
            action_hash text NOT NULL CHECK (action_hash ~ '^[0-9a-f]{64}$'),
            fence bigint NOT NULL CHECK (fence>0),
            installation_id text NOT NULL,
            repository_id text NOT NULL,
            operation text NOT NULL CHECK (operation IN ('github.publish_branch','github.create_pull_request')),
            branch text NOT NULL CHECK (branch ~ '^buddy/[0-9a-f]{32}/r[123]$'),
            base_branch text NOT NULL CHECK (base_branch='main'),
            base_sha text NOT NULL CHECK (base_sha ~ '^[0-9a-f]{40}$'),
            commit_sha text NOT NULL CHECK (commit_sha ~ '^[0-9a-f]{40}$'),
            artifact_sha256 text NOT NULL, title text NOT NULL, body text NOT NULL,
            receipt_digest text NOT NULL CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK ((operation='github.publish_branch' AND artifact_sha256 ~ '^[0-9a-f]{64}$'
                    AND title='' AND body='' AND target_key='ghb:'||encode(sha256(
                        convert_to(repository_id||'/'||branch,'UTF8')),'hex'))
                OR (operation='github.create_pull_request' AND artifact_sha256=''
                    AND length(title) BETWEEN 1 AND 200 AND length(body)<=3000
                    AND target_key='ghp:'||encode(sha256(
                        convert_to(repository_id||'/'||branch||'/'||base_branch,'UTF8')),'hex'))),
            UNIQUE (installation_id,repository_id,operation,branch,base_branch),
            FOREIGN KEY (installation_id,repository_id)
                REFERENCES fake_provider.github_bases(installation_id,repository_id)
        );
        ALTER TABLE fake_provider.github_effects OWNER TO buddy_fake_provider_owner;
        GRANT SELECT ON fake_provider.github_bases,fake_provider.github_effects
            TO buddy_fake_reader,buddy_fake_provider;
        GRANT INSERT ON fake_provider.github_effects TO buddy_fake_provider;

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
                'artifact_held', 'artifact_deleting', 'artifact_deleted','verified_outcome','github_receipt')
        );
    """)


def _enrollment() -> None:
    op.execute("""
        -- No historical goal is upgraded. Two publication modes are disjoint.
        CREATE TABLE goals.github_publish_requirements (
            goal_id uuid PRIMARY KEY REFERENCES goals.context_requirements(goal_id)
        );
        ALTER TABLE goals.github_publish_requirements OWNER TO buddy_goals_owner;
        ALTER TABLE goals.github_publish_requirements ENABLE ROW LEVEL SECURITY;
        GRANT SELECT ON goals.github_publish_requirements TO buddy_gateway,
            buddy_executor_service,buddy_workflow_worker;
        GRANT INSERT (goal_id) ON goals.github_publish_requirements TO buddy_workflow_worker;
        CREATE POLICY read_github_requirement ON goals.github_publish_requirements FOR SELECT
            TO buddy_gateway,buddy_executor_service,buddy_workflow_worker
            USING (goals.managed_workflow(goal_id));
        CREATE POLICY pin_github_requirement ON goals.github_publish_requirements FOR INSERT
            TO buddy_workflow_worker WITH CHECK (
                EXISTS (SELECT FROM goals.goals g WHERE g.id=github_publish_requirements.goal_id
                    AND g.status='COMMITTED' AND identity.active_owner(g.actor_id,g.project_id)
                    AND g.intent='review_repository' AND g.criteria=jsonb_build_array('tests_pass')
                    AND g.constraints=jsonb_build_object('deploy',false))
                AND EXISTS (SELECT FROM goals.context_requirements c
                    WHERE c.goal_id=github_publish_requirements.goal_id AND c.backend_mode='managed_key')
                AND NOT EXISTS (SELECT FROM plans.plan_revisions r
                    WHERE r.goal_id=github_publish_requirements.goal_id)
                AND NOT EXISTS (SELECT FROM goals.fixture_publish_requirements f
                    WHERE f.goal_id=github_publish_requirements.goal_id)
            );
        -- Two concurrent statements cannot see each other's uncommitted
        -- pins. Partition them on the immutable goal criteria as well: P05
        -- must never be selected for the P06 isolated tests_pass profile.
        CREATE POLICY disjoint_fixture ON goals.fixture_publish_requirements AS RESTRICTIVE
            FOR INSERT TO buddy_workflow_worker WITH CHECK (
                EXISTS (SELECT FROM goals.goals g WHERE g.id=fixture_publish_requirements.goal_id
                    AND NOT (g.criteria ? 'tests_pass'))
                AND NOT EXISTS (SELECT FROM goals.github_publish_requirements c
                    WHERE c.goal_id=fixture_publish_requirements.goal_id)
            );

        -- The discriminator is derived, never a second caller-supplied value.
        ALTER TABLE policy.action_proposals
            DROP CONSTRAINT action_proposals_goal_id_plan_revision_task_id_key,
            ADD COLUMN operation text GENERATED ALWAYS AS
                (canonical_json::jsonb#>>'{payload,operation}') STORED NOT NULL,
            ADD CHECK (operation IN ('fake_publish','github.publish_branch','github.create_pull_request')),
            ADD UNIQUE (goal_id,plan_revision,task_id,operation),
            ADD UNIQUE (id,goal_id,project_id,actor_id,plan_revision,task_id,operation,action_hash);
    """)


def _links() -> None:
    op.execute("""
        -- A second link family, not an extension of the P05 single action's
        -- canonical evidence preimage. Every Git action has the original verified
        -- diff outcome link; the PR also references the exact successful branch.
        CREATE TABLE artifacts.github_actions (
            action_id uuid PRIMARY KEY, action_hash text NOT NULL,
            goal_id uuid NOT NULL, project_id uuid NOT NULL, actor_id uuid NOT NULL,
            revision integer NOT NULL, task_id text NOT NULL CHECK (task_id='verify'),
            operation text NOT NULL, artifact_id uuid NOT NULL, artifact_sha256 text NOT NULL,
            attempt_id uuid NOT NULL, result_id uuid NOT NULL, branch_action_id uuid,
            commit_sha text NOT NULL CHECK (commit_sha='300ff5b01625425a54e0c2bc7d1571aa7ba884b2'),
            link_type text GENERATED ALWAYS AS ('OUTCOME'::text) STORED,
            role text GENERATED ALWAYS AS ('diff'::text) STORED,
            CHECK ((operation='github.create_pull_request')=(branch_action_id IS NOT NULL)),
            CHECK (operation IN ('github.publish_branch','github.create_pull_request')),
            FOREIGN KEY (action_id,goal_id,project_id,actor_id,revision,task_id,operation,action_hash)
                REFERENCES policy.action_proposals
                (id,goal_id,project_id,actor_id,plan_revision,task_id,operation,action_hash),
            FOREIGN KEY (artifact_id,project_id,actor_id,artifact_sha256)
                REFERENCES artifacts.artifacts(id,project_id,actor_id,sha256),
            FOREIGN KEY (artifact_id,link_type,attempt_id,role)
                REFERENCES artifacts.links(artifact_id,link_type,attempt_id,role),
            FOREIGN KEY (attempt_id,goal_id,project_id,revision,task_id)
                REFERENCES tasks.task_attempts(id,goal_id,project_id,revision,task_id),
            FOREIGN KEY (result_id,attempt_id) REFERENCES tasks.task_results(id,attempt_id)
        );
        ALTER TABLE artifacts.github_actions OWNER TO buddy_artifacts_owner;
        CREATE TABLE executor.github_receipts (
            action_id uuid PRIMARY KEY REFERENCES artifacts.github_actions(action_id),
            action_hash text NOT NULL,
            goal_id uuid NOT NULL, project_id uuid NOT NULL, actor_id uuid NOT NULL,
            revision integer NOT NULL, task_id text NOT NULL, operation text NOT NULL,
            artifact_id uuid NOT NULL, artifact_sha256 text NOT NULL,
            attempt_id uuid NOT NULL, result_id uuid NOT NULL, branch_action_id uuid,
            commit_sha text NOT NULL, external_ref text NOT NULL, receipt_digest text NOT NULL,
            fence bigint NOT NULL UNIQUE,
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            UNIQUE (goal_id,revision,operation),
            UNIQUE (action_id,artifact_id,goal_id,revision,commit_sha),
            FOREIGN KEY (action_id,goal_id,project_id,actor_id,revision,task_id,operation,action_hash)
                REFERENCES policy.action_proposals
                (id,goal_id,project_id,actor_id,plan_revision,task_id,operation,action_hash),
            CHECK (external_ref='github:'||action_id::text||':'||commit_sha)
        );
        ALTER TABLE executor.github_receipts OWNER TO buddy_executor_owner;
        ALTER TABLE artifacts.github_actions ADD FOREIGN KEY
            (branch_action_id,artifact_id,goal_id,revision,commit_sha)
            REFERENCES executor.github_receipts(action_id,artifact_id,goal_id,revision,commit_sha);
        GRANT USAGE ON SCHEMA artifacts,audit TO buddy_executor_owner;
        GRANT USAGE ON SCHEMA policy TO buddy_artifacts_owner;
        GRANT INSERT ON audit.audit_events TO buddy_executor_owner;
        GRANT SELECT ON artifacts.github_actions TO buddy_executor_owner,buddy_workflow_worker;
        GRANT SELECT ON executor.github_receipts TO buddy_policy_owner,buddy_workflow_worker;
    """)


def _proof() -> None:
    op.execute("""
        -- The no-login Tasks owner already owns private dispatch specs. Give
        -- only its proof function enough metadata to cross-check the scope.
        GRANT USAGE ON SCHEMA identity,goals,plans,artifacts,executor TO buddy_tasks_owner;
        GRANT SELECT (id,active) ON identity.identities TO buddy_tasks_owner;
        GRANT SELECT (id,active,scope_key) ON identity.projects TO buddy_tasks_owner;
        GRANT SELECT (actor_id,project_id,role,active) ON identity.memberships TO buddy_tasks_owner;
        GRANT EXECUTE ON FUNCTION identity.active_owner(uuid,uuid), goals.managed_workflow(uuid)
            TO buddy_tasks_owner;
        GRANT SELECT (id,actor_id,project_id,intent,criteria,constraints,target,draft_digest)
            ON goals.goals TO buddy_tasks_owner;
        CREATE POLICY proof_goal ON goals.goals FOR SELECT TO buddy_tasks_owner
            USING (goals.managed_workflow(id));
        GRANT SELECT (goal_id) ON goals.github_publish_requirements TO buddy_tasks_owner;
        GRANT SELECT (goal_id,backend_mode) ON goals.context_requirements TO buddy_tasks_owner;
        GRANT SELECT (goal_id,project_id,revision,plan_hash,status,registry_manifest_id)
            ON plans.plan_revisions TO buddy_tasks_owner;
        -- A current ciphertext check in Workflow cannot establish that no
        -- memory correction occurred between release and dispatch. Bind a
        -- conservative metadata-only fingerprint to this specific revision.
        ALTER TABLE plans.context_bindings ADD COLUMN github_context_hash text
            CHECK (github_context_hash ~ '^[0-9a-f]{64}$');
        CREATE FUNCTION memory.github_context_hash(p_project uuid,p_actor uuid)
        RETURNS text LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $memory$
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended(
                'memory:'||p_project::text||':'||p_actor::text,0));
            RETURN (
                SELECT encode(sha256(convert_to(coalesce(string_agg(f.id::text||':'||
                    f.version::text,',' ORDER BY f.id),''),'UTF8')),'hex')
                FROM memory.facts f
                WHERE f.project_id=p_project AND f.actor_id=p_actor
                  AND f.deleted_at IS NULL AND f.superseded_at IS NULL
                  AND f.expires_at>clock_timestamp() AND f.retain_until>clock_timestamp()
            );
        END $memory$;
        ALTER FUNCTION memory.github_context_hash(uuid,uuid) OWNER TO buddy_memory_owner;
        REVOKE ALL ON FUNCTION memory.github_context_hash(uuid,uuid) FROM PUBLIC;
        GRANT USAGE ON SCHEMA memory TO buddy_tasks_owner;
        GRANT EXECUTE ON FUNCTION memory.github_context_hash(uuid,uuid) TO buddy_tasks_owner;
        CREATE FUNCTION plans.bind_github_context() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $pin$
        BEGIN
            IF EXISTS (SELECT FROM goals.github_publish_requirements f WHERE f.goal_id=NEW.goal_id) THEN
                NEW.github_context_hash := memory.github_context_hash(NEW.project_id,NEW.actor_id);
            END IF;
            RETURN NEW;
        END $pin$;
        ALTER FUNCTION plans.bind_github_context() OWNER TO buddy_tasks_owner;
        REVOKE ALL ON FUNCTION plans.bind_github_context() FROM PUBLIC;
        CREATE TRIGGER github_context BEFORE INSERT ON plans.context_bindings
            FOR EACH ROW EXECUTE FUNCTION plans.bind_github_context();

        GRANT SELECT (goal_id,project_id,revision,plan_hash,actor_id,github_context_hash)
            ON plans.context_bindings TO buddy_tasks_owner;
        DO $proof$
        DECLARE relation regclass;
        BEGIN
            FOREACH relation IN ARRAY ARRAY['goals.github_publish_requirements',
                'goals.context_requirements','plans.plan_revisions','plans.context_bindings']::regclass[]
            LOOP
                EXECUTE format('CREATE POLICY proof_read ON %s FOR SELECT TO buddy_tasks_owner
                    USING (goals.managed_workflow(goal_id))',relation);
            END LOOP;
        END $proof$;
        GRANT SELECT (id,actor_id,project_id,sha256,state,media_type,mode,retain_until)
            ON artifacts.artifacts TO buddy_tasks_owner;
        GRANT SELECT (goal_id,project_id,actor_id,revision,task_id,attempt_id,outcome_id,
                      artifact_id,link_type,role,sha256) ON artifacts.links TO buddy_tasks_owner;
        CREATE POLICY proof_blob ON artifacts.artifacts FOR SELECT TO buddy_tasks_owner
            USING (identity.active_owner(actor_id,project_id));
        CREATE POLICY proof_link ON artifacts.links FOR SELECT TO buddy_tasks_owner
            USING (identity.active_owner(actor_id,project_id));
        GRANT SELECT (goal_id,project_id,actor_id,revision,operation,action_id,receipt_digest,
                      artifact_id) ON executor.github_receipts TO buddy_tasks_owner;

        -- Only for the closed ASCII fixture (integers, no floats). Canonical
        -- object key ordering must not depend on server locale or jsonb storage.
        CREATE FUNCTION tasks.fixture_json(j jsonb) RETURNS text
        LANGUAGE plpgsql STRICT IMMUTABLE SET search_path=pg_catalog AS $canon$
        BEGIN
            CASE jsonb_typeof(j)
            WHEN 'object' THEN
                RETURN (SELECT '{'||coalesce(string_agg(to_json(k)::text||':'||
                    tasks.fixture_json(v),',' ORDER BY k COLLATE "C"),'')||'}' FROM jsonb_each(j) kv(k,v));
            WHEN 'array' THEN
                RETURN (SELECT '['||coalesce(string_agg(tasks.fixture_json(v),',' ORDER BY n),'')||']'
                    FROM jsonb_array_elements(j) WITH ORDINALITY elem(v,n));
            ELSE RETURN j::text;
            END CASE;
        END $canon$;
        ALTER FUNCTION tasks.fixture_json(jsonb) OWNER TO buddy_tasks_owner;
        REVOKE ALL ON FUNCTION tasks.fixture_json(jsonb) FROM PUBLIC;
        GRANT USAGE ON SCHEMA tasks TO buddy_artifacts_owner;
        GRANT EXECUTE ON FUNCTION tasks.fixture_json(jsonb) TO buddy_artifacts_owner;

        CREATE FUNCTION policy.github_proof(p_project uuid,p_actor uuid,p_goal uuid,p_revision integer)
        RETURNS TABLE(artifact_id uuid,artifact_sha256 text,commit_sha text,base_sha text,
                      source_sha256 text,valid_until timestamptz,branch_action_id uuid,
                      branch_receipt_digest text)
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $proof$
            WITH checked AS (
                SELECT t.task_id,l.artifact_id,l.sha256,e.image_digest,
                       least(r.valid_until,b.retain_until) AS deadline
                FROM goals.goals g
                JOIN goals.github_publish_requirements f ON f.goal_id=g.id
                JOIN identity.projects j ON j.id=g.project_id
                JOIN goals.context_requirements c ON c.goal_id=g.id
                JOIN plans.plan_revisions v ON v.goal_id=g.id AND v.project_id=g.project_id
                JOIN plans.context_bindings k ON (k.goal_id,k.revision,k.plan_hash)=(v.goal_id,v.revision,v.plan_hash)
                JOIN tasks.tasks t ON (t.goal_id,t.project_id,t.revision)=(g.id,g.project_id,v.revision)
                JOIN tasks.strategy_selections sel ON
                    (sel.goal_id,sel.revision,sel.task_id)=(t.goal_id,t.revision,t.task_id)
                JOIN tasks.task_results r ON r.logical_work_id=sel.logical_work_id
                JOIN tasks.task_attempts a ON a.id=r.attempt_id AND a.evidence_ref=r.id
                JOIN tasks.runtime_specs s ON s.attempt_id=a.id AND s.logical_work_id=sel.logical_work_id
                JOIN tasks.runtime_evidence e ON e.result_id=r.id AND e.spec_digest=s.spec_digest
                JOIN artifacts.links l ON l.outcome_id=r.id AND l.attempt_id=a.id AND l.role='diff'
                    AND l.actor_id=g.actor_id AND l.link_type='OUTCOME' AND l.sha256=e.patch_digest
                JOIN artifacts.artifacts b ON b.id=l.artifact_id AND b.mode=c.backend_mode
                LEFT JOIN tasks.task_results dep ON dep.goal_id=t.goal_id AND dep.revision=t.revision
                    AND dep.task_id='patch' AND t.task_id='verify'
                WHERE (g.project_id,g.actor_id,g.id,v.revision)=(p_project,p_actor,p_goal,p_revision)
                    AND g.intent='review_repository' AND g.criteria=jsonb_build_array('tests_pass')
                    AND g.constraints=jsonb_build_object('deploy',false)
                    AND c.backend_mode='managed_key'
                    AND j.scope_key='demo-a' AND lower(g.target) IN ('demo','demo-a')
                    AND identity.active_owner(g.actor_id,g.project_id)
                    AND v.status='ACTIVE' AND v.registry_manifest_id='registry_fixture_v2'
                    AND k.actor_id=g.actor_id AND k.project_id=g.project_id
                    AND k.github_context_hash=memory.github_context_hash(g.project_id,g.actor_id)
                    AND NOT EXISTS (SELECT FROM plans.plan_revisions n
                                    WHERE n.goal_id=g.id AND n.revision>v.revision)
                    AND (SELECT count(*) FROM tasks.tasks x
                         WHERE x.goal_id=g.id AND x.revision=v.revision)=2
                    AND (SELECT count(*) FROM tasks.task_dependencies x
                         WHERE x.goal_id=g.id AND x.revision=v.revision)=1
                    AND EXISTS (SELECT FROM tasks.task_dependencies x
                         WHERE x.goal_id=g.id AND x.revision=v.revision
                            AND x.task_id='verify' AND x.depends_on_task_id='patch')
                    AND t.required AND t.status='COMPLETED' AND a.status='COMPLETED'
                    AND t.fence=a.fence AND r.verified AND r.reused_from IS NULL
                    AND b.state='ready' AND b.media_type='text/x-diff' AND b.sha256=l.sha256
                    AND least(r.valid_until,b.retain_until)>clock_timestamp()
                    AND (SELECT count(*) FROM artifacts.links x WHERE x.artifact_id=b.id
                         AND x.link_type IN ('GOAL','TASK','ATTEMPT','OUTCOME')
                         AND x.attempt_id=a.id AND x.outcome_id=r.id AND x.role='diff')=4
                    AND e.input_digest='e1a894022d1a082987b87adecb623438c9e386d86b2b621cff4a5fe7fdf7edc8'
                    AND e.output_digest='ba1a531f581d2e6094e978ed6f7aca7a8d92eeb62c6e7ad73ee692f7f18bc772'
                    AND e.patch_digest='bccfb8a58c315cd1c5ee38f21fd20499c3a740eeef38b5b51fd62d0b75edbf1d'
                    AND e.environment_digest='8ccedb731bf678a2aed3eff35016d0b3bacfd0c1d762477500b8c169f975647a'
                    AND e.baseline_exit_code=1 AND e.post_exit_code=0
                    AND e.verified_at BETWEEN s.issued_at AND s.deadline
                    AND s.spec @> jsonb_build_object('attempt_id',a.id,'fence',t.fence,
                        'task_version',t.version-2,'goal_id',g.id,'project_id',g.project_id,
                        'task_id',t.task_id,'plan_revision',t.revision,'selection_id',sel.selection_id,
                        'logical_work_id',sel.logical_work_id,'verification_rule_version',2,
                        'agent_version',sel.agent_version,'capability_id',t.capability_id,
                        'strategy_id',sel.strategy_id,'scope_digest',sel.scope_digest,
                        'environment_digest',e.environment_digest,'image_digest',e.image_digest,
                        'input_digest',e.input_digest,'max_turns',e.turns)
                    AND ((t.task_id='verify' AND t.capability_id='reviewer.verify'
                        AND e.turns=3 AND s.spec->>'patch_digest'=e.patch_digest)
                        OR (t.task_id='patch' AND t.capability_id='builder.patch' AND e.turns=4))
                    AND s.spec_digest=encode(sha256(convert_to(tasks.fixture_json(s.spec),'UTF8')),'hex')
                    AND r.evidence_digest=encode(sha256(convert_to(tasks.fixture_json(jsonb_build_object(
                        'verification','fixture_independent_replay_v1','spec',s.spec_digest,
                        'draft',g.draft_digest::text,'dependencies',CASE WHEN t.task_id='verify'
                            THEN jsonb_build_object('patch',dep.evidence_digest::text) ELSE '{}'::jsonb END,
                        'baseline_exit_code',1,'post_exit_code',0,'patch',e.patch_digest,
                        'output',e.output_digest,'turns',e.turns)),'UTF8')),'hex')
            )
            SELECT v.artifact_id,v.sha256,'300ff5b01625425a54e0c2bc7d1571aa7ba884b2',
                'df57df3cd64ab46a1a3507ad0b58cf18271a6944',
                '0d1bbc20e9756041ab24e78d281507718cfdee210c2e34a504abd37cad01d516',
                least(v.deadline,p.deadline),b.action_id,b.receipt_digest
            FROM checked v JOIN checked p ON p.image_digest=v.image_digest AND p.task_id='patch'
            LEFT JOIN executor.github_receipts b ON b.goal_id=p_goal AND b.project_id=p_project
                AND b.actor_id=p_actor AND b.revision=p_revision AND b.artifact_id=v.artifact_id
                AND b.operation='github.publish_branch'
            WHERE v.task_id='verify'
        $proof$;
        ALTER FUNCTION policy.github_proof(uuid,uuid,uuid,integer) OWNER TO buddy_tasks_owner;
        REVOKE ALL ON FUNCTION policy.github_proof(uuid,uuid,uuid,integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION policy.github_proof(uuid,uuid,uuid,integer)
            TO buddy_gateway,buddy_workflow_worker,buddy_executor_service,buddy_artifacts_owner;
    """)


def _dispatch() -> None:
    op.execute("""
        CREATE FUNCTION artifacts.bind_github_action() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $bind$
        DECLARE
            proof record;
            payload jsonb;
            branch text := 'buddy/'||replace(NEW.goal_id::text,'-','')||'/r'||NEW.plan_revision::text;
            target text;
        BEGIN
            IF NEW.operation='fake_publish' OR NEW.state='DENIED' THEN RETURN NEW; END IF;
            SELECT * INTO proof FROM policy.github_proof(
                NEW.project_id,NEW.actor_id,NEW.goal_id,NEW.plan_revision);
            IF NOT FOUND OR NEW.state<>'NEEDS_APPROVAL' OR NEW.task_id<>'verify'
                OR (proof.branch_action_id IS NOT NULL)<>(NEW.operation='github.create_pull_request')
            THEN
                RAISE check_violation USING MESSAGE='GITHUB_PROOF_REQUIRED';
            END IF;
            payload := jsonb_build_object('operation',NEW.operation,'installation_id','installation-a',
                'repository_id','demo-a','base_sha',proof.base_sha);
            IF NEW.operation='github.publish_branch' THEN
                payload := payload || jsonb_build_object('branch',branch,'commit_sha',proof.commit_sha,
                    'artifact_sha256',proof.artifact_sha256);
                target := 'ghb:'||encode(sha256(convert_to('demo-a/'||branch,'UTF8')),'hex');
            ELSE
                payload := payload || jsonb_build_object('base_branch','main','head_branch',branch,
                    'head_sha',proof.commit_sha,'title','Review verified fixture patch',
                    'body','Verified patch SHA256: '||proof.artifact_sha256||'; action: '||NEW.id::text);
                target := 'ghp:'||encode(sha256(convert_to('demo-a/'||branch||'/main','UTF8')),'hex');
            END IF;
            IF NEW.target_id<>target OR NEW.action_hash<>encode(sha256(
                convert_to(NEW.canonical_json,'UTF8')),'hex') OR
                NEW.canonical_json<>tasks.fixture_json(jsonb_build_object(
                    'schema_version',2,'action_id',NEW.id,'goal_id',NEW.goal_id,'task_id','verify',
                    'project_id',NEW.project_id,'actor_scope_id',NEW.actor_id,
                    'plan_revision',NEW.plan_revision,'payload',payload))
            THEN
                RAISE check_violation USING MESSAGE='GITHUB_MANIFEST_MISMATCH';
            END IF;
            INSERT INTO artifacts.github_actions
                (action_id,action_hash,goal_id,project_id,actor_id,revision,task_id,operation,
                 artifact_id,artifact_sha256,attempt_id,result_id,branch_action_id,commit_sha)
            SELECT NEW.id,NEW.action_hash,NEW.goal_id,NEW.project_id,NEW.actor_id,NEW.plan_revision,
                NEW.task_id,NEW.operation,l.artifact_id,l.sha256,l.attempt_id,l.outcome_id,
                proof.branch_action_id,proof.commit_sha
            FROM artifacts.links l WHERE l.artifact_id=proof.artifact_id AND l.link_type='OUTCOME'
                AND l.role='diff' AND l.sha256=proof.artifact_sha256;
            IF NOT FOUND THEN RAISE check_violation USING MESSAGE='GITHUB_LINK_REQUIRED'; END IF;
            RETURN NEW;
        END $bind$;
        ALTER FUNCTION artifacts.bind_github_action() OWNER TO buddy_artifacts_owner;
        REVOKE ALL ON FUNCTION artifacts.bind_github_action() FROM PUBLIC;
        CREATE TRIGGER github_link AFTER INSERT ON policy.action_proposals
            FOR EACH ROW EXECUTE FUNCTION artifacts.bind_github_action();

        -- Receipts are derived in the fenced transition transaction, not by
        -- the requester. Late reconciliation does not depend on fresh authority.
        CREATE FUNCTION executor.record_github_receipt() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $record$
        DECLARE link artifacts.github_actions%ROWTYPE;
        BEGIN
            SELECT * INTO link FROM artifacts.github_actions WHERE action_id=NEW.action_id;
            IF NOT FOUND THEN RETURN NEW; END IF;
            IF NEW.retryable THEN RAISE check_violation USING MESSAGE='GITHUB_RETRY_FORBIDDEN'; END IF;
            IF NEW.state<>'SUCCEEDED' THEN RETURN NEW; END IF;
            IF NEW.action_hash<>link.action_hash OR NEW.receipt_digest<>encode(sha256(
                convert_to('github:v1','UTF8')||decode('00','hex')
                ||convert_to(NEW.action_id::text,'UTF8')||decode('00','hex')
                ||convert_to(NEW.resource_key,'UTF8')||decode('00','hex')
                ||convert_to(NEW.action_hash,'UTF8')),'hex')
            THEN
                RAISE check_violation USING MESSAGE='GITHUB_RECEIPT_MISMATCH';
            END IF;
            INSERT INTO executor.github_receipts
                (action_id,action_hash,goal_id,project_id,actor_id,revision,task_id,operation,
                 artifact_id,artifact_sha256,attempt_id,result_id,branch_action_id,commit_sha,
                 external_ref,receipt_digest,fence)
            VALUES (link.action_id,link.action_hash,link.goal_id,link.project_id,link.actor_id,
                link.revision,link.task_id,link.operation,link.artifact_id,link.artifact_sha256,
                link.attempt_id,link.result_id,link.branch_action_id,link.commit_sha,
                NEW.external_ref,NEW.receipt_digest,NEW.fence);
            INSERT INTO audit.audit_events (trace_id,event,result,project_id,actor_id,target_id)
                VALUES (gen_random_uuid(),'github_receipt','allowed',link.project_id,link.actor_id,link.action_id);
            RETURN NEW;
        END $record$;
        ALTER FUNCTION executor.record_github_receipt() OWNER TO buddy_executor_owner;
        REVOKE ALL ON FUNCTION executor.record_github_receipt() FROM PUBLIC;
        CREATE TRIGGER record_github_receipt AFTER INSERT OR UPDATE ON executor.action_ledger
            FOR EACH ROW EXECUTE FUNCTION executor.record_github_receipt();

        -- Preserve the 0006 edge state machine, including its exact P05-only
        -- fixture pin. Add a separate operation-specific predicate on send.
        CREATE OR REPLACE FUNCTION executor.validate_transition() RETURNS trigger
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
                LEFT JOIN goals.fixture_publish_requirements f ON f.goal_id = g.id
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
                    AND NEW.attempt_no <= s.max_attempts
                    AND (
                        (p.operation='fake_publish' AND f.goal_id IS NOT NULL AND p.target_id=ANY(s.targets))
                        OR (p.operation IN ('github.publish_branch','github.create_pull_request')
                            AND f.goal_id IS NULL AND 'demo-a'=ANY(s.targets) AND NEW.attempt_no=1
                            AND EXISTS (
                                SELECT FROM policy.github_proof(
                                    p.project_id,p.actor_id,p.goal_id,p.plan_revision) proof
                                WHERE proof.valid_until>clock_timestamp()
                                    AND (proof.branch_action_id IS NOT NULL)
                                        =(p.operation='github.create_pull_request')
                            ))
                    )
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
        CREATE OR REPLACE FUNCTION executor.owner_receipt(p_project uuid, p_actor uuid, p_action uuid)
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
                        p.operation='fake_publish' AND l.external_ref = 'fake_publish:' || p.id::text
                        AND l.receipt_digest = encode(sha256(
                            convert_to('fake_publish:v1','UTF8') || decode('00','hex')
                            || convert_to(p.id::text,'UTF8') || decode('00','hex')
                            || convert_to(p.target_id,'UTF8') || decode('00','hex')
                            || convert_to(p.action_hash,'UTF8')
                        ), 'hex')
                    ) OR EXISTS (
                        SELECT FROM executor.github_receipts r WHERE r.action_id=p.id
                            AND r.action_hash=p.action_hash AND r.operation=p.operation
                            AND r.receipt_digest=l.receipt_digest AND r.external_ref=l.external_ref
                            AND r.fence=l.fence
                    ))
                ))
        $receipt$;

    """)


def _outcomes() -> None:
    op.execute("""
        ALTER TABLE tasks.strategy_selections
            ADD UNIQUE (logical_work_id,selection_id,verification_rule_version);
        CREATE TABLE verification.verified_outcomes (
            schema_version integer NOT NULL DEFAULT 2 CHECK (schema_version=2),
            outcome_id uuid PRIMARY KEY, project_id uuid NOT NULL, goal_id uuid NOT NULL,
            task_id text NOT NULL, revision integer NOT NULL,
            logical_work_id uuid NOT NULL UNIQUE, selection_id uuid NOT NULL UNIQUE,
            final_attempt_id uuid NOT NULL UNIQUE, verification_rule_version integer NOT NULL,
            result_id uuid UNIQUE, evidence_digest text, evidence_refs text[] NOT NULL,
            verified_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            reused_artifact boolean NOT NULL, learning_eligible boolean NOT NULL,
            -- This closed verifier has no independent proof for diagnostic labels.
            label text NOT NULL CHECK (label IN ('success','excluded')),
            test_passed boolean, criteria_passed boolean, security_passed boolean,
            exclusion_reason text NOT NULL CHECK (exclusion_reason IN
                ('none','not_executed','reused_artifact','ineligible_provenance','unsupported_context')),
            CHECK ((exclusion_reason='none')=learning_eligible),
            CHECK ((label='excluded')=NOT learning_eligible),
            CHECK (NOT reused_artifact OR (NOT learning_eligible AND exclusion_reason='reused_artifact')),
            CHECK ((result_id IS NULL)=(evidence_digest IS NULL)),
            CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
            CHECK (label<>'success' OR (test_passed AND criteria_passed AND security_passed) IS TRUE),
            CHECK (cardinality(evidence_refs) BETWEEN 1 AND 30 AND array_ndims(evidence_refs)=1
                AND array_position(evidence_refs,NULL) IS NULL),
            UNIQUE (logical_work_id,selection_id),
            FOREIGN KEY (logical_work_id,selection_id,verification_rule_version)
                REFERENCES tasks.strategy_selections(logical_work_id,selection_id,verification_rule_version),
            FOREIGN KEY (logical_work_id,goal_id,project_id,revision,task_id)
                REFERENCES tasks.strategy_selections(logical_work_id,goal_id,project_id,revision,task_id),
            FOREIGN KEY (final_attempt_id,goal_id,project_id,revision,task_id)
                REFERENCES tasks.task_attempts(id,goal_id,project_id,revision,task_id),
            FOREIGN KEY (result_id,final_attempt_id) REFERENCES tasks.task_results(id,attempt_id)
        );
        ALTER TABLE verification.verified_outcomes OWNER TO buddy_verification_owner;
        ALTER TABLE verification.verified_outcomes ENABLE ROW LEVEL SECURITY;
        CREATE POLICY managed_work ON verification.verified_outcomes TO buddy_workflow_worker
            USING (goals.managed_workflow(goal_id));
        GRANT SELECT,INSERT (schema_version,outcome_id,project_id,goal_id,task_id,revision,
            logical_work_id,selection_id,final_attempt_id,verification_rule_version,result_id,
            evidence_digest,evidence_refs,reused_artifact,learning_eligible,label,
            test_passed,criteria_passed,security_passed,exclusion_reason)
            ON verification.verified_outcomes TO buddy_workflow_worker;

        -- The trusted Verification repository and Tasks share the workflow
        -- process. Use its existing read rights: there is no elevated INSERT.
        CREATE FUNCTION verification.guard_outcome() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $guard$
        DECLARE
            proof record;
            refs text[] := ARRAY['attempt:'||NEW.final_attempt_id::text];
        BEGIN
            SELECT a.status,a.evidence_ref,r.evidence_digest,r.reused_from,r.verified,r.valid_until,
                t.status AS task_status, e.result_id AS runtime_result,e.patch_digest
            INTO proof FROM tasks.task_attempts a JOIN tasks.tasks t USING (goal_id,revision,task_id)
            LEFT JOIN tasks.task_results r ON r.attempt_id=a.id AND r.logical_work_id=NEW.logical_work_id
            LEFT JOIN tasks.runtime_evidence e ON e.result_id=r.id AND e.attempt_id=a.id
            WHERE a.id=NEW.final_attempt_id AND a.ended_at IS NOT NULL
                AND t.status IN ('COMPLETED','FAILED','CANCELLED','DENIED','REQUIRES_REVIEW')
                AND (t.fence=a.fence OR (t.status='CANCELLED' AND NEW.label='excluded'
                    AND a.status IN ('CANCELLED','SUPERSEDED','RETRY_WAIT') AND t.fence=a.fence+1))
                AND NOT EXISTS (SELECT FROM tasks.task_attempts newer WHERE newer.goal_id=a.goal_id
                    AND newer.revision=a.revision AND newer.task_id=a.task_id
                    AND newer.attempt_no>a.attempt_no);
            IF NOT FOUND OR proof.evidence_ref IS DISTINCT FROM NEW.result_id
                OR proof.evidence_digest::text IS DISTINCT FROM NEW.evidence_digest
                OR (proof.reused_from IS NOT NULL)<>NEW.reused_artifact
                OR (proof.status='REUSED')<>NEW.reused_artifact
                OR (NEW.label='success' AND (
                    proof.status<>'COMPLETED' OR proof.task_status<>'COMPLETED'
                    OR proof.runtime_result IS NULL OR proof.verified IS NOT TRUE
                    OR proof.valid_until<=clock_timestamp()))
            THEN
                RAISE check_violation USING MESSAGE='OUTCOME_LINEAGE_REQUIRED';
            END IF;
            IF NEW.result_id IS NOT NULL THEN
                refs := refs||ARRAY['result:'||NEW.result_id::text,'digest:'||NEW.evidence_digest];
            END IF;
            IF NEW.reused_artifact THEN refs:=array_append(refs,'reused:'||proof.reused_from::text); END IF;
            refs := refs||ARRAY(SELECT 'artifact:'||l.artifact_id::text FROM artifacts.links l
                WHERE l.outcome_id=NEW.result_id AND l.attempt_id=NEW.final_attempt_id
                  AND l.link_type='OUTCOME');
            IF NOT (refs @> NEW.evidence_refs AND refs <@ NEW.evidence_refs
                AND cardinality(refs)=cardinality(NEW.evidence_refs))
            THEN
                RAISE check_violation USING MESSAGE='OUTCOME_REFS_MISMATCH';
            END IF;
            RETURN NEW;
        END $guard$;
        ALTER FUNCTION verification.guard_outcome() OWNER TO buddy_verification_owner;
        REVOKE ALL ON FUNCTION verification.guard_outcome() FROM PUBLIC;
        CREATE TRIGGER verify_lineage BEFORE INSERT ON verification.verified_outcomes
            FOR EACH ROW EXECUTE FUNCTION verification.guard_outcome();

        GRANT USAGE ON SCHEMA identity,goals,executor TO buddy_verification_owner;
        GRANT SELECT (id,active) ON identity.projects,identity.identities TO buddy_verification_owner;
        GRANT SELECT (actor_id,project_id,active,role) ON identity.memberships TO buddy_verification_owner;
        GRANT EXECUTE ON FUNCTION identity.active_owner(uuid,uuid),goals.managed_workflow(uuid)
            TO buddy_verification_owner;
        GRANT SELECT (id,actor_id,project_id) ON goals.goals TO buddy_verification_owner;
        CREATE POLICY verification_owner ON goals.goals FOR SELECT TO buddy_verification_owner
            USING (goals.managed_workflow(id));
        GRANT SELECT (operation,action_id,action_hash,artifact_id,receipt_digest,revision,
                      goal_id,project_id,actor_id) ON executor.github_receipts TO buddy_verification_owner;
        CREATE FUNCTION verification.owner_outcomes(p_project uuid,p_actor uuid,p_goal uuid)
        RETURNS SETOF verification.verified_outcomes
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $outcomes$
            SELECT o.* FROM verification.verified_outcomes o
            JOIN goals.goals g ON g.id=o.goal_id AND g.project_id=o.project_id
            WHERE (g.project_id,g.actor_id,g.id)=(p_project,p_actor,p_goal)
                AND identity.active_owner(p_actor,p_project)
            ORDER BY o.revision,o.task_id
        $outcomes$;
        ALTER FUNCTION verification.owner_outcomes(uuid,uuid,uuid) OWNER TO buddy_verification_owner;
        REVOKE ALL ON FUNCTION verification.owner_outcomes(uuid,uuid,uuid) FROM PUBLIC;
        CREATE FUNCTION verification.owner_receipts(p_project uuid,p_actor uuid,p_goal uuid)
        RETURNS TABLE (operation text,action_id uuid,action_hash text,artifact_id uuid,
                       receipt_digest text,revision integer)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $receipts$
            SELECT r.operation,r.action_id,r.action_hash,r.artifact_id,r.receipt_digest,r.revision
            FROM executor.github_receipts r
            WHERE (r.project_id,r.actor_id,r.goal_id)=(p_project,p_actor,p_goal)
                AND identity.active_owner(p_actor,p_project) AND goals.managed_workflow(p_goal)
            ORDER BY r.revision,r.operation DESC
        $receipts$;
        ALTER FUNCTION verification.owner_receipts(uuid,uuid,uuid) OWNER TO buddy_verification_owner;
        REVOKE ALL ON FUNCTION verification.owner_receipts(uuid,uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION verification.owner_outcomes(uuid,uuid,uuid),
            verification.owner_receipts(uuid,uuid,uuid) TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError(
        "P08 rollback retains exact action, artifact, verification and receipt lineage"
    )
