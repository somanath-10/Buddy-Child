"""Export fixed aggregate production-hardening observations, never scoped records."""

from alembic import op

revision = "0016_monitoring_projection"
down_revision = "0015_owner_console"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_monitor_owner') THEN
                CREATE ROLE buddy_monitor_owner NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='buddy_monitor_reader') THEN
                CREATE ROLE buddy_monitor_reader LOGIN;
            END IF;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_monitor_reader',current_database());
        END $roles$;
        CREATE SCHEMA observability AUTHORIZATION buddy_monitor_owner;
        REVOKE ALL ON SCHEMA observability FROM PUBLIC;
        GRANT USAGE ON SCHEMA observability TO buddy_monitor_reader;
        GRANT USAGE ON SCHEMA goals,tasks,executor,policy,workflow_bridge,notifier,
            learning,shadow,model_gateway TO buddy_monitor_owner;
        GRANT SELECT (status,created_at,updated_at) ON goals.goals TO buddy_monitor_owner;
        GRANT SELECT (id,status,started_at,ended_at,heartbeat_at)
            ON tasks.task_attempts TO buddy_monitor_owner;
        GRANT SELECT (attempt_id,deadline) ON tasks.runtime_specs TO buddy_monitor_owner;
        GRANT SELECT (action_id,attempt_no,fence,state) ON executor.action_ledger TO buddy_monitor_owner;
        GRANT SELECT (action_id,attempt_no,fence,started_at)
            ON executor.action_attempts TO buddy_monitor_owner;
        GRANT SELECT (state,created_at,expires_at) ON policy.action_proposals TO buddy_monitor_owner;
        GRANT SELECT (outcome,created_at) ON policy.policy_decisions TO buddy_monitor_owner;
        GRANT SELECT (delivered_at,last_error) ON workflow_bridge.deliveries TO buddy_monitor_owner;
        GRANT SELECT (notification_id,priority,created_at) ON notifier.requests TO buddy_monitor_owner;
        GRANT SELECT (notification_id,state) ON notifier.deliveries TO buddy_monitor_owner;
        GRANT SELECT (stream_id,high_watermark) ON learning.experience_streams TO buddy_monitor_owner;
        GRANT SELECT (stream_id,consumer_id,through_seq) ON learning.feed_delivery_offsets
            TO buddy_monitor_owner;
        GRANT SELECT (status,created_at) ON learning.requests TO buddy_monitor_owner;
        GRANT SELECT (status,observed_at,latency_ms,prospective_eligible) ON shadow.observations
            TO buddy_monitor_owner;
        GRANT SELECT (currency,reserved_minor,settled_minor,input_tokens,output_tokens,result,created_at)
            ON model_gateway.model_usage TO buddy_monitor_owner;
        CREATE POLICY monitor_aggregate_goals ON goals.goals FOR SELECT
            TO buddy_monitor_owner USING (true);
        CREATE POLICY monitor_aggregate_attempts ON tasks.task_attempts FOR SELECT
            TO buddy_monitor_owner USING (true);
        CREATE POLICY monitor_aggregate_specs ON tasks.runtime_specs FOR SELECT
            TO buddy_monitor_owner USING (true);
        CREATE POLICY monitor_aggregate_actions ON policy.action_proposals FOR SELECT
            TO buddy_monitor_owner USING (true);
        CREATE POLICY monitor_aggregate_workflow_delivery ON workflow_bridge.deliveries FOR SELECT
            TO buddy_monitor_owner USING (true);

        CREATE FUNCTION observability.fleet() RETURNS TABLE(metric text,label text,value double precision)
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
                WHERE delivered_at IS NULL AND coalesce(last_error,'') <> 'EXHAUSTED'
            UNION ALL SELECT 'buddy_monitor_workflow_outbox_failed','',count(*) FROM workflow_bridge.deliveries
                WHERE delivered_at IS NULL AND last_error='EXHAUSTED'
            UNION ALL SELECT 'buddy_monitor_notifier_p0_pending','',count(*) FROM pending_p0
            UNION ALL SELECT 'buddy_monitor_notifier_p0_oldest_seconds','',coalesce(greatest(0,
                extract(epoch FROM statement_timestamp()-min(created_at))),0) FROM pending_p0
            UNION ALL SELECT 'buddy_monitor_feed_max_ack_lag_events','',max(greatest(s.high_watermark-coalesce(d.through_seq,0),0))
                FROM learning.experience_streams s LEFT JOIN learning.feed_delivery_offsets d
                ON d.stream_id=s.stream_id AND d.consumer_id='learner_fixture'
            UNION ALL SELECT 'buddy_monitor_feed_requests',lower(status),count(*)
                FROM learning.requests WHERE status IN ('PENDING','QUARANTINED') GROUP BY status
            UNION ALL SELECT 'buddy_monitor_shadow_observations_1h',lower(status),count(*) FROM shadow_window GROUP BY status
            UNION ALL SELECT 'buddy_monitor_shadow_p95_seconds_1h','',
                percentile_cont(.95) WITHIN GROUP(ORDER BY latency_ms::double precision / 1000) FROM shadow_window
            UNION ALL SELECT 'buddy_monitor_shadow_eligible_ratio_1h','',
                count(*) FILTER(WHERE prospective_eligible)::double precision / nullif(count(*),0)
                FROM shadow_window
        $fleet$;
        ALTER FUNCTION observability.fleet() OWNER TO buddy_monitor_owner;
        REVOKE ALL ON FUNCTION observability.fleet() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION observability.fleet() TO buddy_monitor_reader;
    """)


def downgrade() -> None:
    raise RuntimeError("Disable the optional telemetry profile; preserve the operational schema.")
