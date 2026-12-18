"""Durable P12 typed notifications and strictly fake delivery authority."""

from alembic import op

revision = "0014_durable_notifications"
down_revision = "0013_shadow_kill_switch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _scope()
    _relations()
    _capture()
    _dispatch()
    _owner()


def _scope() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY['buddy_notifier_service','buddy_notifier_fake',
                'buddy_notifier_operator'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN',role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_notifier_service LOGIN;
            ALTER ROLE buddy_notifier_fake LOGIN;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_notifier_service,buddy_notifier_fake',
                current_database());
        END $roles$;
        GRANT USAGE ON SCHEMA notifier TO buddy_notifier_service,buddy_notifier_fake,
            buddy_notifier_operator,buddy_gateway;
        GRANT USAGE ON SCHEMA goals,identity,owner_decisions,policy TO buddy_notifier_owner;
        GRANT EXECUTE ON FUNCTION identity.active_owner(uuid,uuid),goals.managed_workflow(uuid)
            TO buddy_notifier_owner;
        GRANT SELECT (id,active) ON identity.projects,identity.identities TO buddy_notifier_owner;
        GRANT SELECT (actor_id,project_id,active,role) ON identity.memberships TO buddy_notifier_owner;
        GRANT SELECT (id,project_id,actor_id,status) ON goals.goals TO buddy_notifier_owner;
        GRANT SELECT (id,project_id,goal_id,state,expires_at,version) ON owner_decisions.questions
            TO buddy_notifier_owner;
        GRANT SELECT (id,project_id,goal_id,actor_id,state,expires_at,version) ON policy.action_proposals
            TO buddy_notifier_owner;
        CREATE POLICY notifier_managed_goals ON goals.goals FOR SELECT
            TO buddy_notifier_owner USING (goals.managed_workflow(id));
        CREATE POLICY notifier_managed_questions ON owner_decisions.questions FOR SELECT
            TO buddy_notifier_owner USING (goals.managed_workflow(goal_id));
        CREATE POLICY notifier_managed_approvals ON policy.action_proposals FOR SELECT
            TO buddy_notifier_owner USING (goals.managed_workflow(goal_id));
    """)


def _relations() -> None:
    op.execute("""
        CREATE TABLE notifier.requests (
            notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id uuid NOT NULL, actor_id uuid NOT NULL, goal_id uuid NOT NULL,
            subject_kind text NOT NULL,
            subject_ref uuid NOT NULL,
            subject_version integer NOT NULL CHECK (subject_version BETWEEN 1 AND 1000000),
            template_id text NOT NULL, priority text NOT NULL,
            goal_status text NOT NULL CHECK (goal_status IN ('COMMITTED','PLANNING','RUNNING',
                'VERIFYING','WAITING_OWNER','CANCEL_REQUESTED','UNCERTAIN','REQUIRES_REVIEW',
                'COMPLETED','FAILED','PARTIAL','CANCELLED')),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            read_at timestamptz,
            FOREIGN KEY (goal_id,project_id,actor_id) REFERENCES goals.goals(id,project_id,actor_id),
            CHECK ((subject_kind,template_id,priority) IN (
                ('owner_question','owner_question','P0'),('action_approval','action_approval','P0'),
                ('completion','goal_completed','P1'),('failure','goal_failed','P1'),
                ('progress','goal_progress','P2'))),
            CHECK (priority='P0' OR subject_ref=goal_id),
            CHECK (subject_kind<>'completion' OR goal_status='COMPLETED'),
            CHECK (subject_kind<>'failure' OR goal_status IN ('FAILED','PARTIAL','CANCELLED','REQUIRES_REVIEW')),
            UNIQUE (project_id,actor_id,template_id,subject_ref,subject_version)
        );
        CREATE INDEX notifier_owner_page ON notifier.requests
            (project_id,actor_id,priority,created_at DESC,notification_id DESC);
        CREATE UNIQUE INDEX one_progress_hint ON notifier.requests(goal_id) WHERE priority='P2';

        -- Every registration here is synthetic. There is deliberately no column
        -- for a phone number, account address, credential, or live endpoint.
        CREATE TABLE notifier.owner_channels (
            channel_ref uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id uuid NOT NULL REFERENCES identity.projects(id),
            actor_id uuid NOT NULL REFERENCES identity.identities(id),
            kind text NOT NULL CHECK (kind IN ('phone_push','messaging')),
            generation integer NOT NULL DEFAULT 1 CHECK (generation BETWEEN 1 AND 1000000),
            enabled boolean NOT NULL DEFAULT true,
            verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (project_id,actor_id,kind)
        );

        CREATE TABLE notifier.deliveries (
            delivery_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notification_id uuid NOT NULL REFERENCES notifier.requests(notification_id) ON DELETE CASCADE,
            channel text NOT NULL CHECK (channel IN ('in_app','phone_push','messaging')),
            channel_ref uuid REFERENCES notifier.owner_channels(channel_ref),
            channel_generation integer CHECK (channel_generation BETWEEN 1 AND 1000000),
            state text NOT NULL CHECK (state IN ('PENDING','DISPATCHING','SENT','READ','RETRY_WAIT','FAILED')),
            attempt integer NOT NULL DEFAULT 0 CHECK (attempt BETWEEN 0 AND 3),
            fence uuid,
            lease_until timestamptz,
            retry_at timestamptz,
            error_code text CHECK (error_code IN ('OFFLINE','STALE_RECIPIENT','STALE_SUBJECT','EXHAUSTED')),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (notification_id,channel),
            CHECK ((channel='in_app')=(channel_ref IS NULL)),
            CHECK ((channel='in_app')=(channel_generation IS NULL)),
            CHECK (channel<>'in_app' OR (state IN ('SENT','READ') AND attempt=0 AND error_code IS NULL)),
            CHECK (state<>'READ' OR channel='in_app'),
            CHECK ((state='DISPATCHING')=(fence IS NOT NULL)),
            CHECK ((state='DISPATCHING')=(lease_until IS NOT NULL)),
            CHECK ((state='RETRY_WAIT')=(retry_at IS NOT NULL))
        );
        CREATE INDEX notifier_pending_delivery ON notifier.deliveries
            (notification_id,updated_at,delivery_id) WHERE state IN ('PENDING','RETRY_WAIT','DISPATCHING');

        CREATE TABLE notifier.fake_effects (
            delivery_id uuid PRIMARY KEY REFERENCES notifier.deliveries(delivery_id),
            notification_id uuid NOT NULL REFERENCES notifier.requests(notification_id),
            channel_ref uuid NOT NULL REFERENCES notifier.owner_channels(channel_ref),
            channel_generation integer NOT NULL,
            template_id text NOT NULL CHECK (template_id IN
                ('owner_question','action_approval','goal_completed','goal_failed')),
            subject_ref uuid NOT NULL,
            committed_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        ALTER TABLE notifier.requests OWNER TO buddy_notifier_owner;
        ALTER TABLE notifier.owner_channels OWNER TO buddy_notifier_owner;
        ALTER TABLE notifier.deliveries OWNER TO buddy_notifier_owner;
        ALTER TABLE notifier.fake_effects OWNER TO buddy_notifier_owner;
        GRANT SELECT ON notifier.owner_channels TO buddy_notifier_operator;
        GRANT INSERT (project_id,actor_id,kind),UPDATE (enabled,generation)
            ON notifier.owner_channels TO buddy_notifier_operator;

        CREATE FUNCTION notifier.guard_channel_generation() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $generation$
        BEGIN
            IF (NEW.enabled<>OLD.enabled AND NEW.generation<>OLD.generation+1)
                OR (NEW.generation<>OLD.generation AND NEW.generation<>OLD.generation+1) THEN
                RAISE check_violation USING MESSAGE='NOTIFIER_CHANNEL_GENERATION_REQUIRED';
            END IF;
            RETURN NEW;
        END $generation$;
        ALTER FUNCTION notifier.guard_channel_generation() OWNER TO buddy_notifier_owner;
        REVOKE ALL ON FUNCTION notifier.guard_channel_generation() FROM PUBLIC;
        CREATE TRIGGER guard_channel_generation BEFORE UPDATE ON notifier.owner_channels
            FOR EACH ROW EXECUTE FUNCTION notifier.guard_channel_generation();
    """)


def _capture() -> None:
    op.execute("""
        CREATE FUNCTION notifier.seed_deliveries(p_id uuid) RETURNS void
        LANGUAGE plpgsql STRICT SET search_path=pg_catalog AS $seed$
        BEGIN
            INSERT INTO notifier.deliveries(notification_id,channel,state) VALUES(p_id,'in_app','SENT')
            ON CONFLICT (notification_id,channel) DO NOTHING;
            INSERT INTO notifier.deliveries(notification_id,channel,channel_ref,channel_generation,state)
            SELECT r.notification_id,c.kind,c.channel_ref,c.generation,'PENDING'
            FROM notifier.requests r JOIN notifier.owner_channels c
                ON (c.project_id,c.actor_id)=(r.project_id,r.actor_id)
            WHERE r.notification_id=p_id AND r.priority IN ('P0','P1') AND c.enabled
                AND c.verified_at<=clock_timestamp() AND identity.active_owner(r.actor_id,r.project_id)
            ON CONFLICT (notification_id,channel) DO NOTHING;
        END $seed$;

        CREATE FUNCTION notifier.capture_owner_request() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $p0$
        DECLARE
            owner_id uuid;
            goal_state text;
            subject_v integer;
            subject_key uuid;
        BEGIN
            SELECT g.actor_id,g.status INTO STRICT owner_id,goal_state FROM goals.goals g
                WHERE (g.id,g.project_id)=(NEW.goal_id,NEW.project_id);
            IF NEW.template='owner_question' THEN
                subject_key:=NEW.question_id;
                SELECT q.version INTO subject_v FROM owner_decisions.questions q
                    WHERE (q.id,q.project_id,q.goal_id)=(subject_key,NEW.project_id,NEW.goal_id)
                      AND q.state='OPEN' AND q.expires_at>statement_timestamp();
            ELSIF NEW.template='action_approval' THEN
                subject_key:=NEW.action_id;
                SELECT a.version INTO subject_v FROM policy.action_proposals a
                    WHERE (a.id,a.project_id,a.goal_id,a.actor_id)=
                        (subject_key,NEW.project_id,NEW.goal_id,owner_id)
                      AND a.state='NEEDS_APPROVAL' AND a.expires_at>statement_timestamp();
            END IF;
            IF subject_v IS NULL THEN RETURN NULL; END IF;
            INSERT INTO notifier.requests(notification_id,project_id,actor_id,goal_id,subject_kind,
                subject_ref,subject_version,template_id,priority,goal_status)
            VALUES(NEW.id,NEW.project_id,owner_id,NEW.goal_id,NEW.template,subject_key,subject_v,
                NEW.template,'P0',goal_state) ON CONFLICT DO NOTHING;
            IF FOUND THEN PERFORM notifier.seed_deliveries(NEW.id); END IF;
            RETURN NULL;
        END $p0$;

        CREATE FUNCTION notifier.capture_goal_update() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $goals$
        DECLARE
            nid uuid;
            obsolete uuid;
            kind text;
            template text;
        BEGIN
            IF NEW.version<=OLD.version OR NEW.status=OLD.status
                OR NOT goals.managed_workflow(NEW.id) THEN RETURN NULL; END IF;
            IF NEW.status IN ('COMPLETED','FAILED','PARTIAL','CANCELLED','REQUIRES_REVIEW') THEN
                kind:=CASE WHEN NEW.status='COMPLETED' THEN 'completion' ELSE 'failure' END;
                template:=CASE WHEN kind='completion' THEN 'goal_completed' ELSE 'goal_failed' END;
                INSERT INTO notifier.requests(project_id,actor_id,goal_id,subject_kind,subject_ref,
                    subject_version,template_id,priority,goal_status)
                VALUES(NEW.project_id,NEW.actor_id,NEW.id,kind,NEW.id,NEW.version,template,'P1',NEW.status)
                ON CONFLICT DO NOTHING RETURNING notification_id INTO nid;
                IF FOUND THEN PERFORM notifier.seed_deliveries(nid); END IF;
                RETURN NULL;
            END IF;
            -- A hint never waits on another project's operator/UI. Admit only one
            -- writer per scoped bounded hint cache; do not apply this cap to P0/P1.
            IF NOT pg_try_advisory_xact_lock(hashtextextended(
                'notify-progress:'||NEW.project_id::text||':'||NEW.actor_id::text,0))
            THEN RETURN NULL; END IF;
            IF EXISTS (SELECT FROM notifier.requests WHERE goal_id=NEW.id AND priority='P2') THEN
                SELECT notification_id INTO nid FROM notifier.requests
                    WHERE goal_id=NEW.id AND priority='P2' FOR UPDATE SKIP LOCKED;
                IF nid IS NOT NULL THEN
                    UPDATE notifier.requests SET subject_version=NEW.version,goal_status=NEW.status,
                        read_at=NULL WHERE notification_id=nid AND subject_version<NEW.version;
                    IF FOUND THEN UPDATE notifier.deliveries SET state='SENT',updated_at=clock_timestamp()
                        WHERE notification_id=nid AND channel='in_app'; END IF;
                END IF;
                RETURN NULL;
            END IF;
            IF (SELECT count(*) FROM notifier.requests r WHERE
                (r.project_id,r.actor_id,r.priority)=(NEW.project_id,NEW.actor_id,'P2'))>=64 THEN
                SELECT r.notification_id INTO obsolete FROM notifier.requests r WHERE
                    (r.project_id,r.actor_id,r.priority)=(NEW.project_id,NEW.actor_id,'P2')
                    ORDER BY r.created_at,r.notification_id LIMIT 1 FOR UPDATE SKIP LOCKED;
                IF obsolete IS NULL THEN RETURN NULL; END IF;
                DELETE FROM notifier.requests WHERE notification_id=obsolete;
            END IF;
            INSERT INTO notifier.requests(project_id,actor_id,goal_id,subject_kind,subject_ref,
                subject_version,template_id,priority,goal_status)
            VALUES(NEW.project_id,NEW.actor_id,NEW.id,'progress',NEW.id,NEW.version,
                'goal_progress','P2',NEW.status)
            ON CONFLICT DO NOTHING RETURNING notification_id INTO nid;
            IF FOUND THEN PERFORM notifier.seed_deliveries(nid); END IF;
            RETURN NULL;
        END $goals$;

        ALTER FUNCTION notifier.seed_deliveries(uuid) OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.capture_owner_request() OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.capture_goal_update() OWNER TO buddy_notifier_owner;
        REVOKE ALL ON FUNCTION notifier.seed_deliveries(uuid),notifier.capture_owner_request(),
            notifier.capture_goal_update() FROM PUBLIC;
        CREATE TRIGGER materialize_owner_notification AFTER INSERT ON notifier.outbox
            FOR EACH ROW EXECUTE FUNCTION notifier.capture_owner_request();
        CREATE TRIGGER materialize_goal_notifications AFTER UPDATE OF status ON goals.goals
            FOR EACH ROW EXECUTE FUNCTION notifier.capture_goal_update();
    """)


def _dispatch() -> None:
    op.execute("""
        CREATE FUNCTION notifier.claim_delivery(p_priority text)
        RETURNS TABLE(delivery_id uuid,notification_id uuid,channel text,channel_ref uuid,
            template_id text,subject_ref uuid,fence uuid,attempt integer)
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $claim$
        DECLARE
            candidate notifier.deliveries%ROWTYPE;
            request_row notifier.requests%ROWTYPE;
            prior_effect boolean;
        BEGIN
            IF p_priority NOT IN ('P0','P1') THEN RETURN; END IF;
            SELECT d.* INTO candidate
            FROM notifier.requests n JOIN notifier.deliveries d USING(notification_id)
            WHERE n.priority=p_priority AND d.channel<>'in_app'
                AND (d.state='PENDING' OR (d.state='RETRY_WAIT' AND d.retry_at<=clock_timestamp())
                    OR (d.state='DISPATCHING' AND d.lease_until<=clock_timestamp()))
            ORDER BY n.created_at,d.updated_at,d.delivery_id
            LIMIT 1 FOR UPDATE OF d SKIP LOCKED;
            IF NOT FOUND THEN RETURN; END IF;
            IF candidate.attempt>=3 THEN
                prior_effect:=EXISTS(SELECT FROM notifier.fake_effects e
                    WHERE e.delivery_id=candidate.delivery_id);
                UPDATE notifier.deliveries d SET state=CASE WHEN prior_effect THEN 'SENT' ELSE 'FAILED' END,
                    error_code=CASE WHEN prior_effect THEN NULL ELSE 'EXHAUSTED' END,
                    fence=NULL,lease_until=NULL,retry_at=NULL,updated_at=clock_timestamp()
                WHERE d.delivery_id=candidate.delivery_id;
                RETURN;
            END IF;
            UPDATE notifier.deliveries d SET state='DISPATCHING',attempt=d.attempt+1,
                fence=gen_random_uuid(),lease_until=clock_timestamp()+interval '5 seconds',
                retry_at=NULL,error_code=NULL,updated_at=clock_timestamp()
            WHERE d.delivery_id=candidate.delivery_id RETURNING d.* INTO candidate;
            SELECT r.* INTO STRICT request_row FROM notifier.requests r
                WHERE r.notification_id=candidate.notification_id;
            RETURN QUERY SELECT candidate.delivery_id,candidate.notification_id,candidate.channel,
                candidate.channel_ref,request_row.template_id,request_row.subject_ref,
                candidate.fence,candidate.attempt;
        END $claim$;

        CREATE FUNCTION notifier.fake_dispatch(p_delivery uuid,p_fence uuid) RETURNS text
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
                          AND a.state='NEEDS_APPROVAL' AND a.expires_at>clock_now))
                OR (r.priority='P1' AND NOT EXISTS (
                    SELECT FROM goals.goals g WHERE
                        (g.id,g.project_id,g.actor_id,g.status)=(r.goal_id,r.project_id,r.actor_id,r.goal_status)))
            THEN RETURN 'STALE_SUBJECT'; END IF;
            INSERT INTO notifier.fake_effects(delivery_id,notification_id,channel_ref,
                channel_generation,template_id,subject_ref)
            VALUES(p_delivery,r.notification_id,c.channel_ref,c.generation,r.template_id,r.subject_ref);
            RETURN 'SENT';
        END $fake$;

        CREATE FUNCTION notifier.finish_delivery(p_delivery uuid,p_fence uuid,p_result text)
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
            IF p_result='SENT' THEN
                IF NOT prior_effect THEN RETURN 'REFUSED'; END IF;
                next_state:='SENT';
            ELSIF p_result='RETRY' AND d.attempt<3 THEN
                next_state:='RETRY_WAIT';
                code:='OFFLINE';
                next_at:=clock_timestamp()+(50*d.attempt+(get_byte(uuid_send(p_delivery),0)%17))
                    *interval '1 millisecond';
            ELSIF prior_effect THEN
                next_state:='SENT';
            ELSE
                next_state:='FAILED';
                code:=CASE WHEN p_result='RETRY' THEN 'EXHAUSTED' ELSE p_result END;
            END IF;
            UPDATE notifier.deliveries SET state=next_state,error_code=code,retry_at=next_at,
                fence=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE delivery_id=p_delivery;
            RETURN next_state;
        END $finish$;

        ALTER FUNCTION notifier.claim_delivery(text) OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.fake_dispatch(uuid,uuid) OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.finish_delivery(uuid,uuid,text) OWNER TO buddy_notifier_owner;
        REVOKE ALL ON FUNCTION notifier.claim_delivery(text),notifier.fake_dispatch(uuid,uuid),
            notifier.finish_delivery(uuid,uuid,text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION notifier.claim_delivery(text),notifier.finish_delivery(uuid,uuid,text)
            TO buddy_notifier_service;
        GRANT EXECUTE ON FUNCTION notifier.fake_dispatch(uuid,uuid) TO buddy_notifier_fake;
    """)


def _owner() -> None:
    op.execute("""
        CREATE FUNCTION notifier.owner_projection(p_request notifier.requests) RETURNS jsonb
        LANGUAGE sql STABLE STRICT SET search_path=pg_catalog AS $shape$
            SELECT jsonb_build_object('schema_version',2,
                'notification_id',p_request.notification_id,'project_id',p_request.project_id,
                'owner_recipient_ref',p_request.actor_id,'subject_kind',p_request.subject_kind,
                'subject_ref',p_request.subject_ref,'subject_version',p_request.subject_version,
                'template_id',p_request.template_id,'priority',p_request.priority,
                'channels',jsonb_agg(d.channel ORDER BY d.channel),'goal_id',p_request.goal_id,
                'goal_status',p_request.goal_status,'created_at',p_request.created_at,
                'read_at',p_request.read_at,'deliveries',jsonb_agg(jsonb_build_object(
                    'channel',d.channel,'state',d.state,'attempts',d.attempt,
                    'error_code',d.error_code,'updated_at',d.updated_at) ORDER BY d.channel))
            FROM notifier.deliveries d WHERE d.notification_id=p_request.notification_id
        $shape$;

        CREATE FUNCTION notifier.owner_page(p_project uuid,p_actor uuid,p_after uuid,p_limit integer)
        RETURNS SETOF jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $page$
            SELECT notifier.owner_projection(r) FROM notifier.requests r
            WHERE (r.project_id,r.actor_id)=(p_project,p_actor)
                AND identity.active_owner(p_actor,p_project)
                AND p_limit BETWEEN 1 AND 101
                AND (p_after IS NULL OR EXISTS (
                    SELECT FROM notifier.requests cursor_row
                    WHERE (cursor_row.notification_id,cursor_row.project_id,cursor_row.actor_id)=
                        (p_after,p_project,p_actor)
                      AND (r.priority>cursor_row.priority OR (r.priority=cursor_row.priority
                          AND (r.created_at,r.notification_id)<(cursor_row.created_at,cursor_row.notification_id)))
                ))
            ORDER BY r.priority,r.created_at DESC,r.notification_id DESC
            LIMIT greatest(0,least(p_limit,101))
        $page$;

        CREATE FUNCTION notifier.owner_read(p_project uuid,p_actor uuid,p_id uuid) RETURNS jsonb
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $read$
        DECLARE r notifier.requests%ROWTYPE;
        BEGIN
            IF NOT identity.active_owner(p_actor,p_project) THEN RETURN NULL; END IF;
            SELECT * INTO r FROM notifier.requests WHERE
                (notification_id,project_id,actor_id)=(p_id,p_project,p_actor) FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF r.read_at IS NULL THEN
                UPDATE notifier.requests SET read_at=clock_timestamp() WHERE notification_id=p_id
                    RETURNING * INTO r;
                UPDATE notifier.deliveries SET state='READ',updated_at=r.read_at
                    WHERE notification_id=p_id AND channel='in_app' AND state='SENT';
            END IF;
            RETURN notifier.owner_projection(r);
        END $read$;

        ALTER FUNCTION notifier.owner_projection(notifier.requests) OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.owner_page(uuid,uuid,uuid,integer) OWNER TO buddy_notifier_owner;
        ALTER FUNCTION notifier.owner_read(uuid,uuid,uuid) OWNER TO buddy_notifier_owner;
        REVOKE ALL ON FUNCTION notifier.owner_projection(notifier.requests),
            notifier.owner_page(uuid,uuid,uuid,integer),notifier.owner_read(uuid,uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION notifier.owner_page(uuid,uuid,uuid,integer),
            notifier.owner_read(uuid,uuid,uuid) TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError("P12 rollback preserves durable notification history")
