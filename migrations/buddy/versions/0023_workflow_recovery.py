"""Recover from transient relay, planning and executor outages."""

from alembic import op

revision = "0023_workflow_recovery"
down_revision = "0022_external_workflow_closure"
branch_labels = None
depends_on = None


def _budgets() -> None:
    op.execute("""
        -- The fast retry budget is still eight. Later attempts are the slow
        -- stalled lane and explicit operator redrives, all counted here.
        ALTER TABLE workflow_bridge.deliveries
            DROP CONSTRAINT deliveries_attempts_check,
            ADD CONSTRAINT deliveries_attempts_check CHECK (attempts BETWEEN 0 AND 1000000);

        -- generation_no counts model calls that may have been dispatched. A lost
        -- worker leaves its claim open; one later worker may take it over.
        ALTER TABLE plans.generation_claims
            ADD COLUMN generation_no integer NOT NULL DEFAULT 1
                CHECK (generation_no BETWEEN 0 AND 2),
            ADD COLUMN claimed_at timestamptz NOT NULL DEFAULT clock_timestamp();
        GRANT UPDATE (generation_no,claimed_at,shadow_as_of) ON plans.generation_claims
            TO buddy_workflow_worker;
    """)


def _late_reconciliation() -> None:
    op.execute("""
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
                        -- A later, independent read can settle a quarantined effect. It can
                        -- never reopen it: there is no path here back to a send.
                        OR (OLD.state = 'MANUAL_REVIEW' AND NOT NEW.retryable
                            AND NEW.state IN ('SUCCEEDED','FAILED_DEFINITE'))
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
    """)


def _notifications() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION notifier.finish_delivery(p_delivery uuid,p_fence uuid,p_result text)
        RETURNS text LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $finish$
        DECLARE
            d notifier.deliveries%ROWTYPE;
            next_state text;
            code text;
            next_at timestamptz;
            prior_effect boolean;
        BEGIN
            IF p_result NOT IN ('SENT','RETRY','STALE_RECIPIENT','STALE_SUBJECT')
            THEN RETURN 'REFUSED'; END IF;
            SELECT * INTO d FROM notifier.deliveries WHERE delivery_id=p_delivery
                AND state='DISPATCHING' AND fence=p_fence AND lease_until>clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RETURN 'REFUSED'; END IF;
            prior_effect:=EXISTS(SELECT FROM notifier.fake_effects e WHERE e.delivery_id=p_delivery);
            IF p_result='SENT' AND NOT prior_effect THEN RETURN 'REFUSED'; END IF;
            IF prior_effect THEN
                next_state:='SENT';
            ELSIF p_result='RETRY' AND d.attempt<3 THEN
                next_state:='RETRY_WAIT';
                code:='OFFLINE';
                -- Three tries 150 ms apart all land inside one short outage.
                next_at:=clock_timestamp()+(CASE d.attempt WHEN 1 THEN 30 ELSE 600 END
                    +(get_byte(uuid_send(p_delivery),0)%17))*interval '1 second';
            ELSE
                next_state:='FAILED';
                code:=CASE WHEN p_result='RETRY' THEN 'EXHAUSTED' ELSE p_result END;
            END IF;
            UPDATE notifier.deliveries SET state=next_state,error_code=code,retry_at=next_at,
                fence=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE delivery_id=p_delivery;
            RETURN next_state;
        END $finish$;

        CREATE OR REPLACE FUNCTION notifier.fake_dispatch(p_delivery uuid,p_fence uuid) RETURNS text
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $fake$
        DECLARE
            d notifier.deliveries%ROWTYPE;
            r notifier.requests%ROWTYPE;
            c notifier.owner_channels%ROWTYPE;
            clock_now timestamptz := clock_timestamp();
        BEGIN
            SELECT * INTO d FROM notifier.deliveries WHERE delivery_id=p_delivery
                AND state='DISPATCHING' AND fence=p_fence AND lease_until>clock_now
                AND channel IN ('phone_push','messaging') FOR UPDATE;
            IF NOT FOUND THEN RETURN 'REFUSED'; END IF;
            -- An already committed effect is evidence of a past delivery, not
            -- permission to send again even if authorization later changed.
            IF EXISTS (SELECT FROM notifier.fake_effects WHERE delivery_id=p_delivery)
            THEN RETURN 'SENT'; END IF;
            SELECT * INTO STRICT r FROM notifier.requests WHERE notification_id=d.notification_id;
            SELECT * INTO c FROM notifier.owner_channels WHERE channel_ref=d.channel_ref FOR SHARE;
            IF NOT FOUND OR (c.project_id,c.actor_id,c.kind,c.generation)
               IS DISTINCT FROM (r.project_id,r.actor_id,d.channel,d.channel_generation)
                OR NOT c.enabled OR c.verified_at>clock_now
                OR NOT identity.active_owner(r.actor_id,r.project_id)
            THEN RETURN 'STALE_RECIPIENT'; END IF;
            IF (r.subject_kind='owner_question' AND NOT EXISTS (
                    SELECT FROM owner_decisions.questions q WHERE
                        (q.id,q.goal_id,q.project_id,q.version)=(r.subject_ref,r.goal_id,r.project_id,r.subject_version)
                          AND q.state='OPEN' AND q.expires_at>clock_now))
                OR (r.subject_kind='action_approval' AND NOT EXISTS (
                    SELECT FROM policy.action_proposals a WHERE
                        (a.id,a.goal_id,a.project_id,a.actor_id,a.version)=
                            (r.subject_ref,r.goal_id,r.project_id,r.actor_id,r.subject_version)
                          AND a.expires_at>clock_now AND (a.state='NEEDS_APPROVAL'
                              OR policy.can_reopen_retry(a.id,a.version))))
                OR (r.priority='P1' AND NOT EXISTS (
                    SELECT FROM goals.goals g WHERE
                        (g.id,g.project_id,g.actor_id,g.status)=(r.goal_id,r.project_id,r.actor_id,r.goal_status)))
            THEN RETURN 'STALE_SUBJECT'; END IF;
            INSERT INTO notifier.fake_effects(delivery_id,notification_id,channel_ref,
                channel_generation,template_id,subject_ref)
            VALUES(p_delivery,r.notification_id,c.channel_ref,c.generation,r.template_id,r.subject_ref);
            RETURN 'SENT';
        END $fake$;

        -- A second approval of the same action is a new version and needs its own alert.
        CREATE FUNCTION notifier.reopen_approval(p_action uuid,p_version integer) RETURNS boolean
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $reopen$
        DECLARE nid uuid;
        BEGIN
            INSERT INTO notifier.requests(project_id,actor_id,goal_id,subject_kind,subject_ref,
                subject_version,template_id,priority,goal_status)
            SELECT a.project_id,a.actor_id,a.goal_id,'action_approval',a.id,a.version,
                'action_approval','P0',g.status
            FROM policy.action_proposals a JOIN goals.goals g
                ON (g.id,g.project_id,g.actor_id)=(a.goal_id,a.project_id,a.actor_id)
            WHERE a.id=p_action AND a.version=p_version AND a.expires_at>clock_timestamp()
                AND policy.can_reopen_retry(a.id,a.version)
            ON CONFLICT DO NOTHING RETURNING notification_id INTO nid;
            IF nid IS NULL THEN RETURN false; END IF;
            PERFORM notifier.seed_deliveries(nid);
            RETURN true;
        END $reopen$;
        ALTER FUNCTION notifier.reopen_approval(uuid,integer) OWNER TO buddy_notifier_owner;
        REVOKE ALL ON FUNCTION notifier.reopen_approval(uuid,integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION notifier.reopen_approval(uuid,integer) TO buddy_workflow_worker;
        GRANT EXECUTE ON FUNCTION policy.can_reopen_retry(uuid,integer) TO buddy_notifier_owner;
    """)


def _external_closure() -> None:
    # Each domain owner closes only its own rows. require_review runs as the Goals owner,
    # which gains three fixed functions and no table write outside Goals.
    op.execute("""
        CREATE FUNCTION tasks.close_for_review(p_goal uuid) RETURNS SETOF uuid
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $tasks$
        BEGIN
            UPDATE tasks.task_attempts SET status='CANCELLED',ended_at=clock_timestamp(),
                error_code='RECONCILIATION_REQUIRED' WHERE goal_id=p_goal AND status='RUNNING';
            RETURN QUERY WITH fenced AS (
                UPDATE tasks.tasks SET status='REQUIRES_REVIEW',version=version+1,fence=fence+1
                WHERE goal_id=p_goal AND status IN ('PENDING','READY','RUNNING','RETRY_WAIT',
                    'VERIFYING','WAITING_OWNER','WAITING_APPROVAL','CANCEL_REQUESTED')
                RETURNING project_id,goal_id,revision,task_id
            ) SELECT coalesce(s.logical_work_id,f.goal_id) FROM fenced f
              LEFT JOIN tasks.strategy_selections s USING(project_id,goal_id,revision,task_id);
        END $tasks$;
        CREATE FUNCTION owner_decisions.close_for_review(p_goal uuid) RETURNS SETOF uuid
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $question$
            UPDATE owner_decisions.questions SET state='CANCELLED',version=version+1
            WHERE goal_id=p_goal AND state='OPEN' RETURNING id
        $question$;
        -- An action that may already have been sent keeps its approval evidence.
        CREATE FUNCTION policy.close_for_review(p_goal uuid) RETURNS SETOF uuid
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $action$
            UPDATE policy.action_proposals p SET state='INVALIDATED',version=p.version+1
            WHERE p.goal_id=p_goal AND p.state IN ('NEEDS_APPROVAL','APPROVED')
                AND NOT EXISTS (SELECT FROM executor.action_ledger l
                    WHERE l.action_id=p.id AND l.state<>'FAILED_DEFINITE')
            RETURNING p.id
        $action$;
        ALTER FUNCTION tasks.close_for_review(uuid) OWNER TO buddy_tasks_owner;
        ALTER FUNCTION owner_decisions.close_for_review(uuid) OWNER TO buddy_owner_decisions_owner;
        ALTER FUNCTION policy.close_for_review(uuid) OWNER TO buddy_policy_owner;
        REVOKE ALL ON FUNCTION tasks.close_for_review(uuid),owner_decisions.close_for_review(uuid),
            policy.close_for_review(uuid) FROM PUBLIC;
        GRANT USAGE ON SCHEMA tasks,owner_decisions,policy TO buddy_goals_owner;
        GRANT EXECUTE ON FUNCTION tasks.close_for_review(uuid),
            owner_decisions.close_for_review(uuid),policy.close_for_review(uuid)
            TO buddy_goals_owner;

        CREATE OR REPLACE FUNCTION workflow_bridge.require_review(
            p_goal uuid, p_run text, p_command uuid, p_reason text
        ) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $review$
        DECLARE
            scope_id uuid;
            closed uuid;
        BEGIN
            -- The relay has inspected the exact pinned Temporal run. This is
            -- a one-way transition; no task or workflow can be restarted here.
            IF p_reason IS NULL OR p_reason NOT IN ('UNCONFIRMED','FAILED','TIMED_OUT','CANCELED','TERMINATED') THEN
                RETURN false;
            END IF;
            UPDATE goals.goals g SET status = 'REQUIRES_REVIEW', version = g.version + 1
            WHERE g.id = p_goal
              AND g.status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'PARTIAL', 'REQUIRES_REVIEW')
              AND EXISTS (
                  SELECT 1 FROM workflow_bridge.deliveries d
                  WHERE d.goal_id = p_goal AND d.command_id = p_command
                    AND d.signal_kind IS NULL AND d.run_id = p_run AND d.delivered_at IS NOT NULL
              )
            RETURNING g.project_id INTO scope_id;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
            VALUES (gen_random_uuid(), 'goal_finalization_unconfirmed', 'quarantined', scope_id, p_goal);
            -- The supervisor is gone, so nothing else will ever close these.
            FOR closed IN SELECT tasks.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'task_state_changed', 'quarantined', scope_id, closed);
            END LOOP;
            FOR closed IN SELECT owner_decisions.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'question_cancelled', 'allowed', scope_id, closed);
            END LOOP;
            FOR closed IN SELECT policy.close_for_review(p_goal) LOOP
                INSERT INTO audit.audit_events (trace_id, event, result, project_id, target_id)
                VALUES (gen_random_uuid(), 'action_invalidated', 'denied', scope_id, closed);
            END LOOP;
            RETURN true;
        END
        $review$;
    """)


def upgrade() -> None:
    _budgets()
    _late_reconciliation()
    _notifications()
    _external_closure()


def downgrade() -> None:
    raise RuntimeError("Preserve delivery counts, plan claims and settled effects during rollback")
