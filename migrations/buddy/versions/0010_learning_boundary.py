"""Write only verified, scrubbed outcome events and expose narrowly scoped delivery."""

from alembic import op

revision = "0010_learning_boundary"
down_revision = "0009_github_publication"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _relations()
    _verification()
    _delivery()


def _relations() -> None:
    op.execute("""
        DO $roles$
        DECLARE role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY['buddy_learning_owner', 'buddy_learning_feed',
                'buddy_learning_reviewer', 'buddy_learning_archive'] LOOP
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN',role_name);
                END IF;
            END LOOP;
            ALTER ROLE buddy_learning_feed LOGIN;
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO buddy_learning_feed',
                current_database());
        END $roles$;
        CREATE SCHEMA learning AUTHORIZATION buddy_learning_owner;
        REVOKE ALL ON SCHEMA learning FROM PUBLIC;
        GRANT USAGE ON SCHEMA learning TO buddy_workflow_worker,buddy_learning_feed,
            buddy_learning_reviewer,buddy_learning_archive;

        CREATE TABLE learning.experience_streams (
            stream_id text PRIMARY KEY
                DEFAULT ('stream_'||replace(gen_random_uuid()::text,'-',''))
                CHECK (stream_id ~ '^stream_[0-9a-f]{32}$'),
            project_id uuid NOT NULL UNIQUE REFERENCES identity.projects(id),
            high_watermark bigint NOT NULL DEFAULT 0
                CHECK (high_watermark BETWEEN 0 AND 9007199254740991),
            retention_floor bigint NOT NULL DEFAULT 0
                CHECK (retention_floor BETWEEN 0 AND high_watermark)
        );
        CREATE TABLE learning.requests (
            outcome_id uuid PRIMARY KEY REFERENCES verification.verified_outcomes(outcome_id),
            stream_id text NOT NULL REFERENCES learning.experience_streams(stream_id),
            event_id text NOT NULL UNIQUE
                DEFAULT ('event_'||replace(gen_random_uuid()::text,'-',''))
                CHECK (event_id ~ '^event_[0-9a-f]{32}$'),
            outcome_opaque_id text NOT NULL UNIQUE
                DEFAULT ('outcome_'||replace(gen_random_uuid()::text,'-',''))
                CHECK (outcome_opaque_id ~ '^outcome_[0-9a-f]{32}$'),
            fields jsonb NOT NULL,
            status text NOT NULL DEFAULT 'PENDING'
                CHECK (status IN ('PENDING','PUBLISHED','QUARANTINED')),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            quarantined_at timestamptz,
            UNIQUE (outcome_id,stream_id)
        );
        CREATE TABLE learning.experience_outbox (
            stream_id text NOT NULL, seq bigint NOT NULL CHECK (seq BETWEEN 1 AND 9007199254740991),
            event_id text NOT NULL UNIQUE CHECK (event_id ~ '^event_[0-9a-f]{32}$'),
            outcome_id uuid NOT NULL,
            event_type text NOT NULL CHECK (event_type IN
                ('verified_outcome','correction','tombstone')),
            correction_revision integer NOT NULL CHECK (correction_revision BETWEEN 0 AND 10000),
            canonical_json text NOT NULL CHECK (octet_length(canonical_json) BETWEEN 2 AND 2048),
            digest text NOT NULL CHECK (digest=encode(sha256(convert_to(canonical_json,'UTF8')),'hex')),
            committed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK ((event_type='verified_outcome')=(correction_revision=0)),
            PRIMARY KEY (stream_id,seq),
            UNIQUE (outcome_id,correction_revision),
            FOREIGN KEY (outcome_id,stream_id) REFERENCES learning.requests(outcome_id,stream_id)
        );
        CREATE TABLE learning.feed_delivery_offsets (
            consumer_id text NOT NULL CHECK (consumer_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$'),
            stream_id text NOT NULL REFERENCES learning.experience_streams(stream_id),
            served_through bigint NOT NULL DEFAULT 0
                CHECK (served_through BETWEEN 0 AND 9007199254740991),
            through_seq bigint NOT NULL DEFAULT 0 CHECK (through_seq BETWEEN 0 AND served_through),
            last_event_id text REFERENCES learning.experience_outbox(event_id),
            last_event_digest text CHECK (last_event_digest ~ '^[0-9a-f]{64}$'),
            CHECK ((through_seq=0)=(last_event_id IS NULL)),
            CHECK ((through_seq=0)=(last_event_digest IS NULL)),
            PRIMARY KEY (consumer_id,stream_id)
        );
        ALTER TABLE learning.experience_streams OWNER TO buddy_learning_owner;
        ALTER TABLE learning.requests OWNER TO buddy_learning_owner;
        ALTER TABLE learning.experience_outbox OWNER TO buddy_learning_owner;
        ALTER TABLE learning.feed_delivery_offsets OWNER TO buddy_learning_owner;

        -- All emitted event values are vetted, flat JSON scalars. Sort keys in
        -- C collation and hash the exact UTF-8 bytes, not PostgreSQL's JSON text.
        CREATE FUNCTION learning.canonical(p_event jsonb) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $canonical$
            SELECT '{'||string_agg(to_json(key)::text||':'||value::text, ','
                ORDER BY key COLLATE "C")||'}' FROM jsonb_each(p_event)
        $canonical$;
        ALTER FUNCTION learning.canonical(jsonb) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.canonical(jsonb) FROM PUBLIC;
    """)


def _verification() -> None:
    op.execute("""
        GRANT USAGE ON SCHEMA tasks,goals TO buddy_learning_owner;
        GRANT EXECUTE ON FUNCTION goals.managed_workflow(uuid) TO buddy_learning_owner;
        GRANT SELECT (selection_id,goal_id,task_type,strategy_id,strategy_version,
            agent_major_version,selector_version,complexity,environment)
            ON tasks.strategy_selections TO buddy_learning_owner;
        GRANT SELECT (id,goal_id,started_at,ended_at) ON tasks.task_attempts TO buddy_learning_owner;
        CREATE POLICY learning_selection ON tasks.strategy_selections FOR SELECT
            TO buddy_learning_owner USING (goals.managed_workflow(goal_id));
        CREATE POLICY learning_attempt ON tasks.task_attempts FOR SELECT
            TO buddy_learning_owner USING (goals.managed_workflow(goal_id));

        CREATE FUNCTION learning.request_outcome() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $request$
        DECLARE
            target_stream text;
        BEGIN
            IF NOT NEW.learning_eligible THEN
                RETURN NULL; -- Historical rows are never scanned or backfilled.
            END IF;
            INSERT INTO learning.experience_streams(project_id) VALUES (NEW.project_id)
            ON CONFLICT (project_id) DO NOTHING;
            SELECT stream_id INTO STRICT target_stream FROM learning.experience_streams
                WHERE project_id=NEW.project_id FOR NO KEY UPDATE;

            -- Only deterministic post-verification fields. No opaque user or repo strings.
            INSERT INTO learning.requests(outcome_id,stream_id,fields)
            SELECT NEW.outcome_id,target_stream,jsonb_build_object(
                'schema_version',2,
                'event_type','verified_outcome',
                'occurred_at',to_char(NEW.verified_at AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                'task_type',s.task_type,'strategy_id',s.strategy_id,
                'strategy_version',s.strategy_version,'agent_major_version',s.agent_major_version,
                'selector_version',s.selector_version,'complexity',s.complexity,
                'environment',s.environment,'verification_rule_version',NEW.verification_rule_version,
                'duration_ms',least(86400000, greatest(0,
                    floor(extract(epoch FROM a.ended_at-a.started_at)*1000)))::bigint,
                'label',NEW.label,'test_passed',NEW.test_passed,'criteria_passed',NEW.criteria_passed,
                'security_passed',NEW.security_passed)
            FROM tasks.strategy_selections s,tasks.task_attempts a
            WHERE s.selection_id=NEW.selection_id AND a.id=NEW.final_attempt_id;
            IF NOT FOUND THEN
                RAISE check_violation USING MESSAGE='LEARNING_PROVENANCE_REQUIRED';
            END IF;
            RETURN NULL;
        END $request$;

        CREATE FUNCTION learning.require_outcome_handled() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $require$
        BEGIN
            IF NEW.learning_eligible AND NOT EXISTS (
                SELECT FROM learning.requests r WHERE r.outcome_id=NEW.outcome_id
                    AND r.status IN ('PUBLISHED','QUARANTINED')
            ) THEN
                RAISE check_violation USING MESSAGE='LEARNING_OUTCOME_UNHANDLED';
            END IF;
            RETURN NULL;
        END $require$;

        CREATE FUNCTION learning.prepare_outcome(p_outcome uuid) RETURNS jsonb
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $prepare$
        DECLARE
            r learning.requests%ROWTYPE;
            current_high bigint;
        BEGIN
            SELECT * INTO r FROM learning.requests WHERE outcome_id=p_outcome;
            IF NOT FOUND OR r.status='PUBLISHED' THEN RETURN NULL; END IF;
            SELECT high_watermark INTO STRICT current_high FROM learning.experience_streams
                WHERE stream_id=r.stream_id FOR NO KEY UPDATE;
            SELECT * INTO STRICT r FROM learning.requests WHERE outcome_id=p_outcome;
            IF r.status='PUBLISHED' THEN RETURN NULL; END IF;
            RETURN r.fields||jsonb_build_object('stream_id',r.stream_id,'seq',current_high+1,
                'event_id',r.event_id,'outcome_opaque_id',r.outcome_opaque_id);
        END $prepare$;

        -- Private low-level append; only owned routines can validate and call it.
        CREATE FUNCTION learning.append_event(p_outcome uuid,p_canonical text) RETURNS bigint
        LANGUAGE plpgsql STRICT SET search_path=pg_catalog AS $append$
        DECLARE
            r learning.requests%ROWTYPE;
            current_high bigint;
            event_body jsonb := p_canonical::jsonb;
            kind text := event_body->>'event_type';
            event_key text := event_body->>'event_id';
            rev integer := coalesce((event_body->>'correction_revision')::integer,0);
        BEGIN
            SELECT * INTO STRICT r FROM learning.requests WHERE outcome_id=p_outcome;
            SELECT high_watermark INTO STRICT current_high FROM learning.experience_streams
                WHERE stream_id=r.stream_id FOR NO KEY UPDATE;
            IF p_canonical IS DISTINCT FROM learning.canonical(event_body)
                OR event_body->>'stream_id' IS DISTINCT FROM r.stream_id
                OR event_body->>'outcome_opaque_id' IS DISTINCT FROM r.outcome_opaque_id
                OR event_body->>'seq' IS DISTINCT FROM (current_high+1)::text
                OR (kind='verified_outcome' AND event_key IS DISTINCT FROM r.event_id)
                OR (kind IN ('correction','tombstone') AND
                    (r.status<>'PUBLISHED' OR event_body->>'original_event_id' IS DISTINCT FROM
                    r.event_id))
            THEN
                RAISE check_violation USING MESSAGE='LEARNING_EVENT_MISMATCH';
            END IF;
            INSERT INTO learning.experience_outbox(
                stream_id,seq,event_id,outcome_id,event_type,correction_revision,canonical_json,digest
            ) VALUES (r.stream_id,current_high+1,event_key,p_outcome,kind,rev,p_canonical,
                encode(sha256(convert_to(p_canonical,'UTF8')),'hex'));
            UPDATE learning.experience_streams SET high_watermark=current_high+1
                WHERE stream_id=r.stream_id;
            RETURN current_high+1;
        END $append$;

        CREATE FUNCTION learning.publish_outcome(p_outcome uuid,p_canonical text) RETURNS bigint
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $publish$
        DECLARE
            candidate jsonb := learning.prepare_outcome(p_outcome);
            published_seq bigint;
        BEGIN
            IF candidate IS NULL THEN
                SELECT seq INTO published_seq FROM learning.experience_outbox
                    WHERE outcome_id=p_outcome AND correction_revision=0
                    AND canonical_json=p_canonical;
                IF FOUND THEN RETURN published_seq; END IF;
            ELSIF p_canonical=learning.canonical(candidate) THEN
                published_seq:=learning.append_event(p_outcome,p_canonical);
                UPDATE learning.requests SET status='PUBLISHED' WHERE outcome_id=p_outcome;
                RETURN published_seq;
            END IF;
            RAISE check_violation USING MESSAGE='LEARNING_OUTCOME_MISMATCH';
        END $publish$;

        CREATE FUNCTION learning.quarantine_outcome(p_outcome uuid) RETURNS void
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $quarantine$
            UPDATE learning.requests SET status='QUARANTINED',quarantined_at=statement_timestamp()
                WHERE outcome_id=p_outcome AND status='PENDING'
        $quarantine$;

        ALTER FUNCTION learning.request_outcome() OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.require_outcome_handled() OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.prepare_outcome(uuid) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.append_event(uuid,text) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.publish_outcome(uuid,text) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.quarantine_outcome(uuid) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.request_outcome(),learning.require_outcome_handled(),
            learning.prepare_outcome(uuid),learning.append_event(uuid,text),
            learning.publish_outcome(uuid,text),learning.quarantine_outcome(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.prepare_outcome(uuid),learning.publish_outcome(uuid,text),
            learning.quarantine_outcome(uuid) TO buddy_workflow_worker;

        CREATE TRIGGER request_learning_outcome AFTER INSERT ON verification.verified_outcomes
            FOR EACH ROW EXECUTE FUNCTION learning.request_outcome();
        CREATE CONSTRAINT TRIGGER require_learning_outcome AFTER INSERT ON verification.verified_outcomes
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            WHEN (NEW.learning_eligible) EXECUTE FUNCTION learning.require_outcome_handled();
    """)


def _delivery() -> None:
    op.execute("""
        CREATE FUNCTION learning.list_streams(p_consumer text,p_after text,p_limit integer)
        RETURNS TABLE (stream_id text,high_watermark bigint,retention_floor bigint,through_seq bigint)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $list$
            SELECT s.stream_id,s.high_watermark,s.retention_floor,d.through_seq
            FROM learning.experience_streams s JOIN learning.feed_delivery_offsets d USING (stream_id)
            WHERE p_consumer='learner_fixture' AND d.consumer_id=p_consumer
                AND s.stream_id COLLATE "C">p_after COLLATE "C"
                AND p_limit BETWEEN 1 AND 100
            ORDER BY s.stream_id COLLATE "C" LIMIT greatest(0,least(p_limit,100))
        $list$;

        CREATE FUNCTION learning.read_page(p_consumer text,p_stream text,p_after bigint,p_limit integer)
        RETURNS jsonb LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $read$
        DECLARE
            s learning.experience_streams%ROWTYPE;
            d learning.feed_delivery_offsets%ROWTYPE;
            items jsonb;
            next_seq bigint;
        BEGIN
            IF p_consumer<>'learner_fixture' THEN
                RETURN jsonb_build_object('error','NOT_FOUND');
            END IF;
            IF p_limit NOT BETWEEN 1 AND 100 THEN
                RETURN jsonb_build_object('error','INVALID_LIMIT');
            END IF;
            SELECT * INTO s FROM learning.experience_streams WHERE stream_id=p_stream
                AND EXISTS (SELECT FROM learning.feed_delivery_offsets
                    WHERE (consumer_id,stream_id)=(p_consumer,p_stream)) FOR SHARE;
            IF NOT FOUND THEN RETURN jsonb_build_object('error','NOT_FOUND'); END IF;
            SELECT * INTO d FROM learning.feed_delivery_offsets
                WHERE (consumer_id,stream_id)=(p_consumer,p_stream) FOR UPDATE;
            IF NOT FOUND THEN RETURN jsonb_build_object('error','NOT_FOUND'); END IF;
            IF p_after<0 OR p_after>s.high_watermark THEN
                RETURN jsonb_build_object('error','INVALID_CURSOR');
            END IF;
            IF p_after<s.retention_floor THEN
                RETURN jsonb_build_object('error','CHECKPOINT_REQUIRED');
            END IF;
            SELECT coalesce(jsonb_agg(jsonb_build_object('seq',p.seq,'event',p.canonical_json::jsonb,
                'digest',p.digest) ORDER BY p.seq),'[]'::jsonb),coalesce(max(p.seq),p_after)
            INTO items,next_seq FROM (
                SELECT seq,canonical_json,digest FROM learning.experience_outbox
                WHERE stream_id=p_stream AND seq>p_after ORDER BY seq LIMIT p_limit
            ) p;
            IF jsonb_array_length(items)<>next_seq-p_after
                OR next_seq<>least(s.high_watermark,p_after+p_limit) THEN
                RAISE check_violation USING MESSAGE='LEARNING_FEED_GAP';
            END IF;
            IF p_after<=d.served_through AND next_seq>d.served_through THEN
                UPDATE learning.feed_delivery_offsets SET served_through=next_seq
                    WHERE (consumer_id,stream_id)=(p_consumer,p_stream);
            END IF;
            RETURN jsonb_build_object('schema_version',2,'stream_id',p_stream,'after_seq',p_after,
                'events',items,'high_watermark',s.high_watermark,'next_after_seq',next_seq,
                'has_more',next_seq<s.high_watermark);
        END $read$;

        CREATE FUNCTION learning.ack(p_consumer text,p_stream text,p_through bigint,
            p_event text,p_digest text) RETURNS jsonb
        LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $ack$
        DECLARE
            s learning.experience_streams%ROWTYPE;
            d learning.feed_delivery_offsets%ROWTYPE;
        BEGIN
            IF p_consumer<>'learner_fixture' THEN
                RETURN jsonb_build_object('error','NOT_FOUND');
            END IF;
            SELECT * INTO s FROM learning.experience_streams WHERE stream_id=p_stream
                AND EXISTS (SELECT FROM learning.feed_delivery_offsets
                    WHERE (consumer_id,stream_id)=(p_consumer,p_stream)) FOR SHARE;
            IF NOT FOUND THEN RETURN jsonb_build_object('error','NOT_FOUND'); END IF;
            SELECT * INTO d FROM learning.feed_delivery_offsets
                WHERE (consumer_id,stream_id)=(p_consumer,p_stream) FOR UPDATE;
            IF NOT FOUND THEN RETURN jsonb_build_object('error','NOT_FOUND'); END IF;
            IF p_through<1 OR p_through<d.through_seq OR p_through>d.served_through
                OR p_through>s.high_watermark
                OR (p_through=d.through_seq AND (p_event,p_digest) IS DISTINCT FROM
                    (d.last_event_id,d.last_event_digest))
                OR (p_through>d.through_seq AND NOT EXISTS (
                    SELECT FROM learning.experience_outbox e
                    WHERE (e.stream_id,e.seq,e.event_id,e.digest)=(p_stream,p_through,p_event,p_digest)
                ))
            THEN RETURN jsonb_build_object('error','ACK_REJECTED'); END IF;
            IF p_through>d.through_seq THEN
                UPDATE learning.feed_delivery_offsets SET through_seq=p_through,
                    last_event_id=p_event,last_event_digest=p_digest
                    WHERE (consumer_id,stream_id)=(p_consumer,p_stream);
            END IF;
            RETURN jsonb_build_object('schema_version',2,'consumer_id',p_consumer,
                'stream_id',p_stream,'through_seq',p_through,'last_event_id',p_event,
                'last_event_digest',p_digest);
        END $ack$;

        ALTER FUNCTION learning.list_streams(text,text,integer) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.read_page(text,text,bigint,integer) OWNER TO buddy_learning_owner;
        ALTER FUNCTION learning.ack(text,text,bigint,text,text) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.list_streams(text,text,integer),
            learning.read_page(text,text,bigint,integer),learning.ack(text,text,bigint,text,text)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.list_streams(text,text,integer),
            learning.read_page(text,text,bigint,integer),learning.ack(text,text,bigint,text,text)
            TO buddy_learning_feed;
    """)


def downgrade() -> None:
    raise RuntimeError("P09 rollback preserves verified experience and delivery evidence")
