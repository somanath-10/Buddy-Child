"""Sealed advisory-only queue, isolated worker, and scoped post-execution owner view."""

from alembic import op

revision = "0012_shadow_observation"
down_revision = "0011_reviewed_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _schema()
    _queue()
    _observations()


def _schema() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY['buddy_shadow_owner','buddy_shadow_submitter',
                'buddy_shadow_observer'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN',role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_shadow_submitter LOGIN;
            ALTER ROLE buddy_shadow_observer LOGIN;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_shadow_submitter,
                buddy_shadow_observer',current_database());
        END $roles$;
        CREATE SCHEMA shadow AUTHORIZATION buddy_shadow_owner;
        REVOKE ALL ON SCHEMA shadow FROM PUBLIC;
        GRANT USAGE ON SCHEMA shadow TO buddy_shadow_submitter,buddy_shadow_observer,buddy_gateway;
        GRANT USAGE ON SCHEMA tasks,goals,identity,verification,learning TO buddy_shadow_owner;
        GRANT SELECT (project_id,stream_id) ON learning.experience_streams TO buddy_shadow_owner;
        GRANT EXECUTE ON FUNCTION goals.managed_workflow(uuid),identity.active_owner(uuid,uuid)
            TO buddy_shadow_owner;
        GRANT SELECT (id,active) ON identity.projects,identity.identities TO buddy_shadow_owner;
        GRANT SELECT (actor_id,project_id,active,role) ON identity.memberships TO buddy_shadow_owner;
        GRANT SELECT (id,project_id,actor_id,status) ON goals.goals TO buddy_shadow_owner;
        GRANT SELECT (selection_id,goal_id,project_id,task_type,complexity,environment,
            agent_major_version,strategy_catalog_version,selector_version,verification_rule_version,
            strategy_id,selected_at) ON tasks.strategy_selections TO buddy_shadow_owner;
        GRANT SELECT (selection_id,outcome_id,goal_id,project_id,label,learning_eligible,reused_artifact)
            ON verification.verified_outcomes TO buddy_shadow_owner;
        CREATE POLICY shadow_managed_goals ON goals.goals FOR SELECT
            TO buddy_shadow_owner USING (goals.managed_workflow(id));
        CREATE POLICY shadow_managed_selections ON tasks.strategy_selections FOR SELECT
            TO buddy_shadow_owner USING (goals.managed_workflow(goal_id));
        CREATE POLICY shadow_managed_outcomes ON verification.verified_outcomes FOR SELECT
            TO buddy_shadow_owner USING (goals.managed_workflow(goal_id));

        CREATE TABLE shadow.queue_limits (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            max_pending integer NOT NULL CHECK (max_pending BETWEEN 1 AND 256)
        );
        INSERT INTO shadow.queue_limits(max_pending) VALUES (64);
        CREATE TABLE shadow.requests (
            context_id text PRIMARY KEY CHECK (context_id ~ '^context_[0-9a-f]{32}$'),
            selection_id uuid NOT NULL UNIQUE REFERENCES tasks.strategy_selections(selection_id),
            as_of timestamptz NOT NULL,
            selected_at timestamptz NOT NULL CHECK (as_of<=selected_at),
            task_type text NOT NULL CHECK (task_type IN ('repository_review','backend_optimization',
                'regression_test','patch_preparation')),
            complexity text NOT NULL CHECK (complexity IN ('low','medium','high')),
            environment text NOT NULL CHECK (environment='synthetic'),
            agent_major_version integer NOT NULL CHECK (agent_major_version BETWEEN 1 AND 100),
            strategy_catalog_version integer NOT NULL CHECK (strategy_catalog_version BETWEEN 1 AND 100),
            selector_version integer NOT NULL CHECK (selector_version BETWEEN 1 AND 100),
            verification_rule_version integer NOT NULL CHECK (verification_rule_version BETWEEN 1 AND 100),
            allowed_strategy_ids text[] NOT NULL CHECK (
                cardinality(allowed_strategy_ids)=1 AND array_ndims(allowed_strategy_ids)=1
                AND array_position(allowed_strategy_ids,NULL) IS NULL
                AND allowed_strategy_ids <@ ARRAY['inspect_first','test_first','baseline_first']),
            state text NOT NULL DEFAULT 'QUEUED' CHECK (state IN ('QUEUED','CLAIMED','DONE')),
            fence uuid,
            lease_until timestamptz,
            enqueued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            CHECK ((state='CLAIMED')=(fence IS NOT NULL)),
            CHECK ((state='CLAIMED')=(lease_until IS NOT NULL))
        );
        CREATE INDEX pending_shadow_requests ON shadow.requests(enqueued_at,context_id)
            WHERE state<>'DONE';
        CREATE TABLE shadow.observations (
            context_id text PRIMARY KEY REFERENCES shadow.requests(context_id),
            status text NOT NULL CHECK (status IN ('ADVICE','ABSTAIN','TIMEOUT',
                'UNAVAILABLE','INVALID','CIRCUIT_OPEN')),
            observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            latency_ms integer NOT NULL CHECK (latency_ms BETWEEN 0 AND 30000),
            snapshot_available_at timestamptz,
            timing text NOT NULL CHECK (timing IN ('unavailable','late','prior_snapshot')),
            prospective_eligible boolean NOT NULL CHECK (
                prospective_eligible=(status='ADVICE' AND timing='prior_snapshot')),
            advice jsonb CHECK (pg_column_size(advice)<=20000),
            CHECK ((advice IS NOT NULL)=(status IN ('ADVICE','ABSTAIN'))),
            CHECK (snapshot_available_at IS NULL OR advice IS NOT NULL)
        );
        ALTER TABLE shadow.queue_limits OWNER TO buddy_shadow_owner;
        ALTER TABLE shadow.requests OWNER TO buddy_shadow_owner;
        ALTER TABLE shadow.observations OWNER TO buddy_shadow_owner;
    """)


def _queue() -> None:
    op.execute("""
        CREATE FUNCTION shadow.submit_context(p_selection uuid,p_context text,
            p_as_of timestamptz,p_allowed text[]) RETURNS boolean
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $submit$
        BEGIN
            IF p_context !~ '^context_[0-9a-f]{32}$' OR NOT isfinite(p_as_of)
                OR cardinality(p_allowed)<>1 OR array_ndims(p_allowed)<>1
                OR array_position(p_allowed,NULL) IS NOT NULL
            THEN RETURN false; END IF;
            -- Producer insertion never waits for another producer's admission.
            IF NOT pg_try_advisory_xact_lock(719830,10) THEN RETURN false; END IF;
            IF EXISTS (SELECT FROM shadow.requests r WHERE r.selection_id=p_selection) THEN
                RETURN EXISTS (SELECT FROM shadow.requests r WHERE r.selection_id=p_selection
                    AND (r.context_id,r.as_of,r.allowed_strategy_ids)=(p_context,p_as_of,p_allowed));
            END IF;
            IF (SELECT count(*) FROM shadow.requests WHERE state<>'DONE') >=
                coalesce((SELECT max_pending FROM shadow.queue_limits),0)
            THEN RETURN false; END IF;
            -- In the sealed fixture each capability offers exactly one strategy;
            -- rederive every other scalar from the trusted persisted selection.
            INSERT INTO shadow.requests(context_id,selection_id,as_of,selected_at,task_type,
                complexity,environment,agent_major_version,strategy_catalog_version,
                selector_version,verification_rule_version,allowed_strategy_ids)
            SELECT p_context,s.selection_id,p_as_of,s.selected_at,s.task_type,s.complexity,
                s.environment,s.agent_major_version,s.strategy_catalog_version,
                s.selector_version,s.verification_rule_version,p_allowed
            FROM tasks.strategy_selections s
            WHERE s.selection_id=p_selection AND s.environment='synthetic'
                AND p_allowed=ARRAY[s.strategy_id] AND p_as_of<=s.selected_at
                AND s.selected_at-p_as_of<=interval '5 minutes'
            ON CONFLICT DO NOTHING;
            RETURN FOUND;
        END $submit$;

        CREATE FUNCTION shadow.claim_context()
        RETURNS TABLE(context_id text,fence uuid,request jsonb)
        LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $claim$
            WITH next AS (
                SELECT r.context_id FROM shadow.requests r
                WHERE r.state='QUEUED' OR (r.state='CLAIMED' AND r.lease_until<=clock_timestamp())
                ORDER BY r.enqueued_at,r.context_id FOR UPDATE SKIP LOCKED LIMIT 1
            ), leased AS (
                UPDATE shadow.requests r SET state='CLAIMED',fence=gen_random_uuid(),
                    lease_until=clock_timestamp()+interval '5 seconds' FROM next
                WHERE r.context_id=next.context_id RETURNING r.*
            )
            SELECT r.context_id,r.fence,jsonb_build_object('schema_version',2,'context_id',r.context_id,
                'as_of',to_char(r.as_of AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                'task_type',r.task_type,'complexity',r.complexity,'environment',r.environment,
                'agent_major_version',r.agent_major_version,
                'strategy_catalog_version',r.strategy_catalog_version,'selector_version',r.selector_version,
                'verification_rule_version',r.verification_rule_version,
                'allowed_strategy_ids',r.allowed_strategy_ids)
            FROM leased r
        $claim$;
        ALTER FUNCTION shadow.submit_context(uuid,text,timestamptz,text[]) OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.claim_context() OWNER TO buddy_shadow_owner;
        REVOKE ALL ON FUNCTION shadow.submit_context(uuid,text,timestamptz,text[]),
            shadow.claim_context() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION shadow.submit_context(uuid,text,timestamptz,text[])
            TO buddy_shadow_submitter;
        GRANT EXECUTE ON FUNCTION shadow.claim_context() TO buddy_shadow_observer;
    """)


def _observations() -> None:
    op.execute("""
        CREATE FUNCTION shadow.valid_advice(p_doc jsonb,p_context text,p_allowed text[],
            p_abstain boolean) RETURNS boolean
        LANGUAGE plpgsql STRICT SET search_path=pg_catalog AS $shape$
        DECLARE
            doc_fields text[] := ARRAY['schema_version','context_id','advice_id','learner_version',
                'data_as_of','watermarks','mode','abstain','reason','ranked'];
            score_fields text[] := ARRAY['strategy_id','trials','successes','posterior_mean',
                'interval_95_low','interval_95_high'];
            mark_fields text[] := ARRAY['stream_id','seq'];
            entry jsonb;
            trials numeric;
            successes numeric;
            mean numeric;
            lower_bound numeric;
            upper_bound numeric;
            seen text[] := ARRAY[]::text[];
            stated_watermark numeric := 0;
        BEGIN
            IF jsonb_typeof(p_doc) IS DISTINCT FROM 'object' OR pg_column_size(p_doc)>20000
                OR NOT (p_doc ?& doc_fields) OR p_doc-doc_fields<>'{}'
                OR (p_doc->'schema_version') IS DISTINCT FROM '2'::jsonb
                OR (p_doc->>'context_id') IS DISTINCT FROM p_context
                OR (p_doc->>'mode') IS DISTINCT FROM 'L0'
                OR (p_doc->'abstain') IS DISTINCT FROM to_jsonb(p_abstain)
                OR coalesce(p_doc->>'advice_id','') !~ '^advice_[0-9a-f]{32}$'
                OR coalesce(p_doc->>'learner_version','') !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'
                OR coalesce(p_doc->>'data_as_of','') !~
                    '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]{1,6})?Z$'
                OR jsonb_typeof(p_doc->'watermarks') IS DISTINCT FROM 'array'
                OR jsonb_typeof(p_doc->'ranked') IS DISTINCT FROM 'array'
                OR jsonb_typeof(p_doc->'learner_version') IS DISTINCT FROM 'string'
            THEN RETURN false; END IF;
            IF jsonb_array_length(p_doc->'watermarks')>100
                OR (p_abstain AND (jsonb_array_length(p_doc->'ranked')<>0
                    OR coalesce(p_doc->>'reason','') NOT IN ('insufficient_data','unknown_context',
                        'uncertain','stale','incompatible_version','unavailable')))
                OR (NOT p_abstain AND (jsonb_array_length(p_doc->'ranked')<>1
                    OR (p_doc->>'reason') IS DISTINCT FROM 'none'))
            THEN RETURN false; END IF;
            FOR entry IN SELECT jsonb_array_elements(p_doc->'watermarks') LOOP
                IF jsonb_typeof(entry)<>'object' OR NOT (entry ?& mark_fields)
                    OR entry-mark_fields<>'{}' OR coalesce(entry->>'stream_id','') !~ '^stream_[0-9a-f]{32}$'
                    OR (entry->>'stream_id')=ANY(seen) OR jsonb_typeof(entry->'seq')<>'number'
                    OR coalesce(entry->>'seq','') !~ '^(0|[1-9][0-9]{0,15})$'
                THEN RETURN false; END IF;
                IF (entry->>'seq')::bigint>9007199254740991 THEN RETURN false; END IF;
                seen:=array_append(seen,entry->>'stream_id');
                stated_watermark:=stated_watermark+(entry->>'seq')::bigint;
            END LOOP;
            IF p_abstain THEN RETURN true; END IF;
            entry:=p_doc->'ranked'->0;
            IF jsonb_typeof(entry)<>'object' OR NOT (entry ?& score_fields) OR entry-score_fields<>'{}'
                OR (entry->>'strategy_id') IS DISTINCT FROM p_allowed[1]
                OR EXISTS(SELECT FROM unnest(score_fields) AS f(key)
                    WHERE key<>'strategy_id' AND jsonb_typeof(entry->key) IS DISTINCT FROM 'number')
            THEN RETURN false; END IF;
            trials:=(entry->>'trials')::numeric;
            successes:=(entry->>'successes')::numeric;
            mean:=(entry->>'posterior_mean')::numeric;
            lower_bound:=(entry->>'interval_95_low')::numeric;
            upper_bound:=(entry->>'interval_95_high')::numeric;
            RETURN trials=trunc(trials) AND successes=trunc(successes)
                AND trials BETWEEN 1 AND least(stated_watermark,10000000)
                AND successes BETWEEN 0 AND trials
                AND lower_bound>=0 AND lower_bound<=mean AND mean<=upper_bound AND upper_bound<=1
                AND abs(mean-(successes+1)/(trials+2))<=0.000001;
        EXCEPTION WHEN data_exception THEN
            RETURN false;
        END $shape$;

        CREATE FUNCTION shadow.complete_context(p_context text,p_fence uuid,p_status text,
            p_observation jsonb,p_latency integer,p_snapshot_available_at timestamptz) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $complete$
        DECLARE
            row shadow.requests%ROWTYPE;
            trained_at timestamptz;
            allowed_stream text;
            classification text := 'unavailable';
        BEGIN
            IF p_status IS NULL OR p_status NOT IN ('ADVICE','ABSTAIN','TIMEOUT',
                'UNAVAILABLE','INVALID','CIRCUIT_OPEN') OR p_latency IS NULL
                OR p_latency NOT BETWEEN 0 AND 30000
            THEN RETURN false; END IF;
            SELECT * INTO row FROM shadow.requests WHERE context_id=p_context
                AND state='CLAIMED' AND fence=p_fence AND lease_until>clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            IF p_status IN ('ADVICE','ABSTAIN') THEN
                IF shadow.valid_advice(p_observation,p_context,row.allowed_strategy_ids,p_status='ABSTAIN')
                    IS NOT TRUE THEN RETURN false; END IF;
                -- Only diagnostic model metadata from this exact project's
                -- opaque learning stream may persist or appear in its owner view.
                SELECT scoped.stream_id INTO allowed_stream
                    FROM tasks.strategy_selections pinned
                    JOIN learning.experience_streams scoped USING(project_id)
                    WHERE pinned.selection_id=row.selection_id;
                IF EXISTS (
                    SELECT FROM jsonb_array_elements(p_observation->'watermarks') mark
                    WHERE (mark->>'stream_id') IS DISTINCT FROM allowed_stream
                ) OR (jsonb_array_length(p_observation->'watermarks')=0 AND
                    ((p_observation->>'reason') IS DISTINCT FROM 'unavailable' OR
                     (p_observation->>'learner_version') IS DISTINCT FROM 'beta_v1_unavailable'))
                THEN
                    p_status:='UNAVAILABLE';
                    p_observation:=NULL;
                    p_snapshot_available_at:=NULL;
                END IF;
                IF p_observation IS NOT NULL THEN
                    trained_at:=(p_observation->>'data_as_of')::timestamptz;
                END IF;
                IF p_snapshot_available_at IS NOT NULL THEN
                    IF NOT isfinite(p_snapshot_available_at)
                        OR p_snapshot_available_at>clock_timestamp()
                    THEN RETURN false; END IF;
                    classification:=CASE WHEN greatest(p_snapshot_available_at,trained_at)>row.as_of
                        THEN 'late' ELSE 'prior_snapshot' END;
                END IF;
            ELSIF p_observation IS NOT NULL OR p_snapshot_available_at IS NOT NULL THEN
                RETURN false;
            END IF;
            INSERT INTO shadow.observations(context_id,status,latency_ms,snapshot_available_at,
                timing,prospective_eligible,advice)
            VALUES (p_context,p_status,p_latency,p_snapshot_available_at,classification,
                p_status='ADVICE' AND classification='prior_snapshot',p_observation);
            UPDATE shadow.requests SET state='DONE',fence=NULL,lease_until=NULL
                WHERE context_id=p_context;
            RETURN true;
        EXCEPTION WHEN data_exception THEN
            RETURN false;
        END $complete$;

        CREATE FUNCTION shadow.owner_records(p_project uuid,p_actor uuid,p_goal uuid)
        RETURNS SETOF jsonb LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $read$
            SELECT jsonb_build_object('context_id',r.context_id,'as_of',r.as_of,
                'selected_at',r.selected_at,'actual_strategy_id',s.strategy_id,
                'actual_outcome_id',v.outcome_id,'actual_label',v.label,
                'status',coalesce(a.status,'PENDING'),'observed_at',a.observed_at,
                'latency_ms',a.latency_ms,'snapshot_available_at',a.snapshot_available_at,
                'timing',coalesce(a.timing,'pending'),'prospective_eligible',
                coalesce(a.prospective_eligible,false),'advice',a.advice)
            FROM goals.goals g JOIN tasks.strategy_selections s
                ON (s.project_id,s.goal_id)=(g.project_id,g.id)
            JOIN shadow.requests r USING (selection_id)
            JOIN verification.verified_outcomes v
                ON (v.selection_id,v.project_id,v.goal_id)=(s.selection_id,g.project_id,g.id)
            LEFT JOIN shadow.observations a USING (context_id)
            WHERE (g.project_id,g.actor_id,g.id)=(p_project,p_actor,p_goal)
                AND g.status IN ('COMPLETED','PARTIAL','FAILED','CANCELLED','DENIED','REQUIRES_REVIEW')
                AND v.learning_eligible AND NOT v.reused_artifact
                AND identity.active_owner(p_actor,p_project)
            ORDER BY r.selected_at,r.context_id LIMIT 90
        $read$;
        ALTER FUNCTION shadow.valid_advice(jsonb,text,text[],boolean) OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)
            OWNER TO buddy_shadow_owner;
        ALTER FUNCTION shadow.owner_records(uuid,uuid,uuid) OWNER TO buddy_shadow_owner;
        REVOKE ALL ON FUNCTION shadow.valid_advice(jsonb,text,text[],boolean),
            shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz),
            shadow.owner_records(uuid,uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)
            TO buddy_shadow_observer;
        GRANT EXECUTE ON FUNCTION shadow.owner_records(uuid,uuid,uuid) TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError("P10 rollback preserves immutable shadow evidence; disable the observer")
