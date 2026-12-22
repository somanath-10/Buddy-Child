"""Verified failure evidence for the learner and truthful monitoring."""

from alembic import op

revision = "0025_learning_failures"
down_revision = "0024_owner_data_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _failures()
    _lineage()
    _operators()
    _shadow()
    _monitoring()


def _failures() -> None:
    op.execute("""
        -- One independently confirmed failing check per attempt. Append only: a
        -- runner claim, timeout, denial or generic INVALID_EVIDENCE has no row here.
        CREATE TABLE verification.failure_evidence (
            attempt_id uuid PRIMARY KEY,
            goal_id uuid NOT NULL,
            spec_digest text NOT NULL,
            input_digest text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
            output_digest text NOT NULL CHECK (output_digest ~ '^[0-9a-f]{64}$'),
            patch_digest text NOT NULL CHECK (patch_digest ~ '^[0-9a-f]{64}$'),
            image_digest text NOT NULL CHECK (image_digest ~ '^[0-9a-f]{64}$'),
            environment_digest text NOT NULL CHECK (environment_digest ~ '^[0-9a-f]{64}$'),
            baseline_exit_code integer NOT NULL CHECK (baseline_exit_code=1),
            post_exit_code integer NOT NULL CHECK (post_exit_code=1),
            evidence_digest text NOT NULL UNIQUE CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
            verified_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            FOREIGN KEY (attempt_id,goal_id,spec_digest)
                REFERENCES tasks.runtime_specs(attempt_id,goal_id,spec_digest)
        );
        ALTER TABLE verification.failure_evidence OWNER TO buddy_verification_owner;
        ALTER TABLE verification.failure_evidence ENABLE ROW LEVEL SECURITY;
        CREATE POLICY managed_failure ON verification.failure_evidence TO buddy_workflow_worker
            USING (goals.managed_workflow(goal_id));
        REVOKE ALL ON verification.failure_evidence FROM PUBLIC;
        GRANT SELECT,INSERT (attempt_id,goal_id,spec_digest,input_digest,output_digest,
            patch_digest,image_digest,environment_digest,baseline_exit_code,post_exit_code,
            evidence_digest) ON verification.failure_evidence TO buddy_workflow_worker;

        CREATE FUNCTION verification.guard_failure() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $guard$
        BEGIN
            -- Only the live attempt, inside its sealed deadline and exact pins.
            IF NOT EXISTS (
                SELECT FROM tasks.task_attempts a JOIN tasks.runtime_specs s ON s.attempt_id=a.id
                WHERE a.id=NEW.attempt_id AND a.status='RUNNING' AND a.ended_at IS NULL
                    AND s.goal_id=NEW.goal_id AND s.spec_digest=NEW.spec_digest
                    AND s.deadline>clock_timestamp()
                    AND s.spec->>'input_digest'=NEW.input_digest
                    AND s.spec->>'image_digest'=NEW.image_digest
                    AND s.spec->>'environment_digest'=NEW.environment_digest
            ) THEN
                RAISE check_violation USING MESSAGE='FAILURE_LINEAGE_REQUIRED';
            END IF;
            RETURN NEW;
        END $guard$;
        ALTER FUNCTION verification.guard_failure() OWNER TO buddy_verification_owner;
        REVOKE ALL ON FUNCTION verification.guard_failure() FROM PUBLIC;
        CREATE TRIGGER verify_failure_lineage BEFORE INSERT ON verification.failure_evidence
            FOR EACH ROW EXECUTE FUNCTION verification.guard_failure();

        ALTER TABLE verification.verified_outcomes DROP CONSTRAINT verified_outcomes_label_check;
        ALTER TABLE verification.verified_outcomes ADD CONSTRAINT verified_outcomes_label_check
            CHECK (label IN ('success','failure','excluded'));
        -- A failed task has no result row, only its independent failure digest.
        DO $digest$
        DECLARE old_name text;
        BEGIN
            SELECT c.conname INTO STRICT old_name FROM pg_constraint c
                WHERE c.conrelid='verification.verified_outcomes'::regclass AND c.contype='c'
                AND pg_get_constraintdef(c.oid) LIKE '%(result_id IS NULL) = (evidence_digest IS NULL)%';
            EXECUTE format('ALTER TABLE verification.verified_outcomes DROP CONSTRAINT %I',old_name);
        END $digest$;
        ALTER TABLE verification.verified_outcomes ADD CONSTRAINT verified_outcomes_evidence_check
            CHECK (CASE WHEN label='failure' THEN result_id IS NULL AND evidence_digest IS NOT NULL
                AND test_passed IS FALSE AND criteria_passed IS NULL AND security_passed IS NULL
                ELSE (result_id IS NULL)=(evidence_digest IS NULL) END);

        CREATE OR REPLACE FUNCTION verification.guard_outcome() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $guard$
        DECLARE
            proof record;
            failed text;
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
            IF NOT FOUND THEN
                RAISE check_violation USING MESSAGE='OUTCOME_LINEAGE_REQUIRED';
            END IF;
            -- The specification binds the failing check to this selected logical work.
            SELECT f.evidence_digest INTO failed FROM verification.failure_evidence f
                JOIN tasks.runtime_specs s ON (s.attempt_id,s.goal_id,s.spec_digest)
                    =(f.attempt_id,f.goal_id,f.spec_digest)
                WHERE f.attempt_id=NEW.final_attempt_id AND s.logical_work_id=NEW.logical_work_id;
            IF proof.evidence_ref IS DISTINCT FROM NEW.result_id
                OR (CASE WHEN NEW.label='failure' THEN failed ELSE proof.evidence_digest::text END)
                    IS DISTINCT FROM NEW.evidence_digest
                OR (proof.reused_from IS NOT NULL)<>NEW.reused_artifact
                OR (proof.status='REUSED')<>NEW.reused_artifact
                OR (NEW.label='success' AND (failed IS NOT NULL OR
                    proof.status<>'COMPLETED' OR proof.task_status<>'COMPLETED'
                    OR proof.runtime_result IS NULL OR proof.verified IS NOT TRUE
                    OR proof.valid_until<=clock_timestamp()))
                OR (NEW.label='failure' AND (failed IS NULL
                    OR proof.status<>'FAILED' OR proof.task_status<>'FAILED'))
            THEN
                RAISE check_violation USING MESSAGE='OUTCOME_LINEAGE_REQUIRED';
            END IF;
            IF NEW.label='failure' THEN
                refs := array_append(refs,'digest:'||failed);
            ELSIF NEW.result_id IS NOT NULL THEN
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
    """)


def _lineage() -> None:
    op.execute("""
        -- A restored producer can reuse sequence numbers. Compare the consumer's last
        -- applied event with the feed before serving anything after it. Unenrolled
        -- consumers get NULL here and the usual NOT_FOUND from read_page.
        CREATE FUNCTION learning.cursor_matches(p_consumer text,p_stream text,p_after bigint,
            p_event text,p_digest text) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $lineage$
            SELECT EXISTS (SELECT FROM learning.experience_outbox e
                WHERE (e.stream_id,e.seq,e.event_id,e.digest)=(p_stream,p_after,p_event,p_digest))
            FROM learning.feed_delivery_offsets d
            WHERE p_consumer='learner_fixture' AND (d.consumer_id,d.stream_id)=(p_consumer,p_stream)
        $lineage$;
        ALTER FUNCTION learning.cursor_matches(text,text,bigint,text,text)
            OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.cursor_matches(text,text,bigint,text,text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.cursor_matches(text,text,bigint,text,text)
            TO buddy_learning_feed;
    """)


def _operators() -> None:
    op.execute("""
        DO $role$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_learning_operator') THEN
                CREATE ROLE buddy_learning_operator NOLOGIN;
            END IF;
        END $role$;
        GRANT USAGE ON SCHEMA learning TO buddy_learning_operator;

        -- The approval ID is an audit reference; the database identity is the authority.
        CREATE TABLE learning.operator_actions (
            approval_id uuid PRIMARY KEY
                CHECK (approval_id<>'00000000-0000-0000-0000-000000000000'),
            action text NOT NULL CHECK (action IN ('enroll_stream','retry_quarantined')),
            stream_id text NOT NULL REFERENCES learning.experience_streams(stream_id),
            event_id text REFERENCES learning.experience_outbox(event_id),
            operator_identity text NOT NULL DEFAULT session_user,
            acted_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK ((action='retry_quarantined')=(event_id IS NOT NULL))
        );
        ALTER TABLE learning.operator_actions OWNER TO buddy_learning_owner;
        REVOKE ALL ON learning.operator_actions FROM PUBLIC;

        CREATE FUNCTION learning.operator_streams(p_project uuid)
        RETURNS TABLE(stream_id text,high_watermark bigint,retention_floor bigint,
            through_seq bigint,quarantined bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $streams$
            SELECT s.stream_id,s.high_watermark,s.retention_floor,d.through_seq,
                (SELECT count(*) FROM learning.requests r
                    WHERE r.stream_id=s.stream_id AND r.status='QUARANTINED')
            FROM learning.experience_streams s LEFT JOIN learning.feed_delivery_offsets d
                ON d.stream_id=s.stream_id AND d.consumer_id='learner_fixture'
            WHERE s.project_id=p_project
        $streams$;

        CREATE FUNCTION learning.enroll_stream(p_consumer text,p_stream text,p_approval uuid)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $enroll$
        DECLARE floor_seq bigint;
        BEGIN
            IF p_consumer IS DISTINCT FROM 'learner_fixture' OR p_stream IS NULL
                OR p_approval IS NULL OR p_approval='00000000-0000-0000-0000-000000000000' THEN
                RAISE check_violation USING MESSAGE='ENROLLMENT_REVIEW_REQUIRED';
            END IF;
            SELECT s.retention_floor INTO floor_seq FROM learning.experience_streams s
                WHERE s.stream_id=p_stream FOR UPDATE;
            IF NOT FOUND THEN RAISE check_violation USING MESSAGE='STREAM_NOT_FOUND'; END IF;
            IF EXISTS (SELECT FROM learning.feed_delivery_offsets d
                WHERE (d.consumer_id,d.stream_id)=(p_consumer,p_stream)) THEN
                RETURN false;
            END IF;
            -- Starting behind an archive floor needs its own reviewed bootstrap.
            IF floor_seq>0 THEN
                RAISE check_violation USING MESSAGE='ENROLLMENT_REQUIRES_BOOTSTRAP';
            END IF;
            INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id)
                VALUES (p_consumer,p_stream);
            INSERT INTO learning.operator_actions(approval_id,action,stream_id)
                VALUES (p_approval,'enroll_stream',p_stream);
            RETURN true;
        END $enroll$;

        CREATE FUNCTION learning.quarantined_events(p_stream text,p_limit integer)
        RETURNS TABLE(event_id text,quarantined_at timestamptz)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $listed$
            SELECT r.event_id,r.quarantined_at FROM learning.requests r
            WHERE r.stream_id=p_stream AND r.status='QUARANTINED'
            ORDER BY r.quarantined_at,r.event_id LIMIT greatest(0,least(p_limit,100))
        $listed$;

        -- The same immutable outcome is projected again. An operator cannot supply
        -- a label or field: publish_outcome accepts only the exact SQL candidate.
        CREATE FUNCTION learning.quarantined_candidate(p_event text) RETURNS jsonb
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $candidate$
            SELECT learning.prepare_outcome(r.outcome_id) FROM learning.requests r
            WHERE r.event_id=p_event AND r.status='QUARANTINED'
        $candidate$;

        CREATE FUNCTION learning.retry_quarantined(p_event text,p_canonical text,p_approval uuid)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $retry$
        DECLARE
            request learning.requests%ROWTYPE;
            published bigint;
        BEGIN
            IF p_event IS NULL OR p_canonical IS NULL OR p_approval IS NULL
                OR p_approval='00000000-0000-0000-0000-000000000000' THEN
                RAISE check_violation USING MESSAGE='RETRY_REVIEW_REQUIRED';
            END IF;
            SELECT r.* INTO request FROM learning.requests r
                WHERE r.event_id=p_event AND r.status='QUARANTINED';
            IF NOT FOUND THEN RAISE check_violation USING MESSAGE='QUARANTINE_NOT_FOUND'; END IF;
            published := learning.publish_outcome(request.outcome_id,p_canonical);
            INSERT INTO learning.operator_actions(approval_id,action,stream_id,event_id)
                VALUES (p_approval,'retry_quarantined',request.stream_id,p_event);
            RETURN published;
        END $retry$;

        ALTER FUNCTION learning.operator_streams(uuid) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.enroll_stream(text,text,uuid) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.quarantined_events(text,integer) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.quarantined_candidate(text) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.retry_quarantined(text,text,uuid) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.operator_streams(uuid),
            learning.enroll_stream(text,text,uuid),learning.quarantined_events(text,integer),
            learning.quarantined_candidate(text),learning.retry_quarantined(text,text,uuid)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.operator_streams(uuid),
            learning.enroll_stream(text,text,uuid),learning.quarantined_events(text,integer),
            learning.quarantined_candidate(text),learning.retry_quarantined(text,text,uuid)
            TO buddy_learning_operator;
    """)


def _shadow() -> None:
    op.execute("""
        ALTER TABLE shadow.requests ADD COLUMN attempts smallint NOT NULL DEFAULT 0
            CHECK (attempts BETWEEN 0 AND 5);

        CREATE OR REPLACE FUNCTION shadow.claim_when_enabled()
        RETURNS TABLE(context_id text,fence uuid,request jsonb)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $claim$
        #variable_conflict use_column
        BEGIN
            -- Five lost or refused leases end a diagnostic instead of holding the queue.
            WITH spent AS (
                SELECT r.context_id FROM shadow.requests r
                WHERE r.state='CLAIMED' AND r.lease_until<=clock_timestamp() AND r.attempts>=5
                ORDER BY r.enqueued_at,r.context_id FOR UPDATE SKIP LOCKED LIMIT 16
            ), closed AS (
                UPDATE shadow.requests r SET state='DONE',fence=NULL,lease_until=NULL FROM spent
                WHERE r.context_id=spent.context_id RETURNING r.context_id
            )
            INSERT INTO shadow.observations(context_id,status,latency_ms,timing,prospective_eligible)
            SELECT closed.context_id,'INVALID',0,'unavailable',false FROM closed;
            RETURN QUERY
            WITH next AS (
                SELECT r.context_id FROM shadow.requests r
                WHERE r.state='QUEUED' OR (r.state='CLAIMED' AND r.lease_until<=clock_timestamp()
                    AND r.attempts<5)
                ORDER BY r.enqueued_at,r.context_id FOR UPDATE SKIP LOCKED LIMIT 1
            ), leased AS (
                UPDATE shadow.requests r SET state='CLAIMED',fence=gen_random_uuid(),
                    attempts=r.attempts+1,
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
            FROM leased r;
        END $claim$;

        CREATE OR REPLACE FUNCTION shadow.complete_when_enabled(p_context text,p_fence uuid,p_status text,
            p_observation jsonb,p_latency integer,p_snapshot_available_at timestamptz) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $complete$
        DECLARE
            row shadow.requests%ROWTYPE;
            trained_at timestamptz;
            allowed_stream text;
            classification text := 'unavailable';
            -- Two local hosts may disagree slightly; anything further is a fault.
            tolerated CONSTANT timestamptz := clock_timestamp()+interval '2 seconds';
        BEGIN
            IF p_status IS NULL OR p_status NOT IN ('ADVICE','ABSTAIN','TIMEOUT',
                'UNAVAILABLE','INVALID','CIRCUIT_OPEN') OR p_latency IS NULL
                OR p_latency NOT BETWEEN 0 AND 30000
            THEN RETURN false; END IF;
            SELECT * INTO row FROM shadow.requests WHERE context_id=p_context
                AND state='CLAIMED' AND fence=p_fence AND lease_until>clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            IF p_status IN ('ADVICE','ABSTAIN') THEN
                IF NOT isfinite(p_snapshot_available_at) OR p_snapshot_available_at>tolerated THEN
                    -- Retrying cannot repair a future clock. Record it once and free the slot.
                    p_status:='INVALID';
                    p_observation:=NULL;
                    p_snapshot_available_at:=NULL;
                ELSIF shadow.valid_advice(p_observation,p_context,row.allowed_strategy_ids,p_status='ABSTAIN')
                    IS NOT TRUE THEN RETURN false; END IF;
            END IF;
            IF p_status IN ('ADVICE','ABSTAIN') THEN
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
                    IF trained_at>tolerated THEN
                        p_status:='INVALID';
                        p_observation:=NULL;
                        p_snapshot_available_at:=NULL;
                    END IF;
                END IF;
                IF p_snapshot_available_at IS NOT NULL THEN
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
    """)


def _monitoring() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION observability.fleet()
        RETURNS TABLE(metric text,label text,value double precision)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fleet$
            WITH goals_now AS (SELECT status,created_at,updated_at FROM goals.goals),
            running AS (SELECT id,heartbeat_at FROM tasks.task_attempts WHERE status='RUNNING'),
            open_approval AS (SELECT created_at FROM policy.action_proposals
                WHERE state='NEEDS_APPROVAL' AND expires_at>statement_timestamp()),
            unresolved AS (
                SELECT a.started_at FROM executor.action_ledger l JOIN executor.action_attempts a
                USING(action_id,attempt_no,fence) WHERE l.state IN ('UNKNOWN','RECONCILING','MANUAL_REVIEW')
            ), pending_p0 AS (
                SELECT n.created_at FROM notifier.requests n JOIN notifier.deliveries d USING(notification_id)
                WHERE n.priority='P0' AND d.state IN ('PENDING','DISPATCHING','RETRY_WAIT')
            ), activity_window AS (
                SELECT id,status,ended_at FROM tasks.task_attempts
                WHERE started_at>=statement_timestamp()-interval '1 hour'
            ), model_window AS (
                SELECT reserved_minor,settled_minor,input_tokens,output_tokens,result
                FROM model_gateway.model_usage WHERE currency='USD'
                    AND created_at>=statement_timestamp()-interval '1 hour'
            ), shadow_window AS (
                SELECT status,latency_ms,prospective_eligible FROM shadow.observations
                WHERE observed_at>=statement_timestamp()-interval '1 hour'
            )
            SELECT 'buddy_monitor_goals',lower(status),count(*)::double precision FROM goals_now GROUP BY status
            UNION ALL SELECT 'buddy_monitor_goal_queue_depth','',count(*) FROM goals_now
                WHERE status IN ('COMMITTED','PLANNING')
            UNION ALL SELECT 'buddy_monitor_goal_queue_oldest_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(created_at))),0)
                FROM goals_now WHERE status IN ('COMMITTED','PLANNING')
            UNION ALL SELECT 'buddy_monitor_goal_wall_p95_seconds_1h','',
                percentile_cont(.95) WITHIN GROUP(ORDER BY extract(epoch FROM updated_at-created_at)::double precision)
                FROM goals_now WHERE status IN ('COMPLETED','FAILED','PARTIAL','CANCELLED','REQUIRES_REVIEW')
                    AND updated_at>=statement_timestamp()-interval '1 hour'
            UNION ALL SELECT 'buddy_monitor_activity_attempts_1h',lower(status),count(*)
                FROM activity_window WHERE status IN ('RUNNING','COMPLETED','FAILED','RETRY_WAIT','CANCELLED','SUPERSEDED','REUSED')
                GROUP BY status
            UNION ALL SELECT 'buddy_monitor_oldest_running_heartbeat_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(heartbeat_at))),0) FROM running
            UNION ALL SELECT 'buddy_monitor_sandbox_active_leases','',count(*) FROM running a
                JOIN tasks.runtime_specs r ON r.attempt_id=a.id
            UNION ALL SELECT 'buddy_monitor_sandbox_deadline_overruns_1h','',count(*)
                FROM activity_window a JOIN tasks.runtime_specs s ON s.attempt_id=a.id
                WHERE a.ended_at>s.deadline AND a.status NOT IN ('COMPLETED','REUSED')
            UNION ALL SELECT 'buddy_monitor_model_tokens_1h','input',coalesce(sum(input_tokens),0) FROM model_window
            UNION ALL SELECT 'buddy_monitor_model_tokens_1h','output',coalesce(sum(output_tokens),0) FROM model_window
            UNION ALL SELECT 'buddy_monitor_model_cost_minor_usd_1h','reserved',coalesce(sum(reserved_minor),0)
                FROM model_window WHERE result='pending'
            UNION ALL SELECT 'buddy_monitor_model_cost_minor_usd_1h','settled',coalesce(sum(settled_minor),0)
                FROM model_window
            UNION ALL SELECT 'buddy_monitor_policy_decisions_1h',lower(outcome),count(*)
                FROM policy.policy_decisions WHERE created_at>=statement_timestamp()-interval '1 hour'
                GROUP BY outcome
            UNION ALL SELECT 'buddy_monitor_approval_waiting','',count(*) FROM open_approval
            UNION ALL SELECT 'buddy_monitor_approval_oldest_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(created_at))),0) FROM open_approval
            UNION ALL SELECT 'buddy_monitor_action_unresolved','',count(*) FROM unresolved
            UNION ALL SELECT 'buddy_monitor_action_unresolved_oldest_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(started_at))),0) FROM unresolved
            UNION ALL SELECT 'buddy_monitor_workflow_outbox_pending','',count(*) FROM workflow_bridge.deliveries
                WHERE delivered_at IS NULL AND coalesce(last_error,'TRANSIENT')='TRANSIENT'
            UNION ALL SELECT 'buddy_monitor_workflow_outbox_failed','',count(*) FROM workflow_bridge.deliveries
                WHERE delivered_at IS NULL AND last_error<>'TRANSIENT'
            UNION ALL SELECT 'buddy_monitor_notifier_p0_pending','',count(*) FROM pending_p0
            UNION ALL SELECT 'buddy_monitor_notifier_p0_oldest_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(created_at))),0) FROM pending_p0
            UNION ALL SELECT 'buddy_monitor_feed_max_ack_lag_events','',max(greatest(s.high_watermark-d.through_seq,0))
                FROM learning.experience_streams s JOIN learning.feed_delivery_offsets d
                ON d.stream_id=s.stream_id AND d.consumer_id='learner_fixture'
            UNION ALL SELECT 'buddy_monitor_feed_unenrolled_streams','',count(*)
                FROM learning.experience_streams s WHERE NOT EXISTS (
                    SELECT FROM learning.feed_delivery_offsets d
                    WHERE d.stream_id=s.stream_id AND d.consumer_id='learner_fixture')
            UNION ALL SELECT 'buddy_monitor_feed_requests',lower(status),count(*)
                FROM learning.requests WHERE status IN ('PENDING','QUARANTINED') GROUP BY status
            UNION ALL SELECT 'buddy_monitor_shadow_observations_1h',lower(status),count(*) FROM shadow_window GROUP BY status
            UNION ALL SELECT 'buddy_monitor_shadow_p95_seconds_1h','',
                percentile_cont(.95) WITHIN GROUP(ORDER BY latency_ms::double precision / 1000) FROM shadow_window
            UNION ALL SELECT 'buddy_monitor_shadow_eligible_ratio_1h','',
                count(*) FILTER(WHERE prospective_eligible)::double precision / nullif(count(*),0)
                FROM shadow_window
        $fleet$;
    """)


def downgrade() -> None:
    raise RuntimeError("Retain verified failures, operator audit and shadow records; roll forward")
