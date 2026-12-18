-- Materialize only the current, validated contribution. No operational backfill.
DO $role$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='child_statistics_owner') THEN
        CREATE ROLE child_statistics_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
END $role$;

GRANT USAGE ON SCHEMA learner TO child_statistics_owner;
GRANT SELECT (stream_id, event_id, tombstoned) ON learner.origins TO child_statistics_owner;

CREATE TABLE learner.strategy_stats (
    stream_id text NOT NULL REFERENCES learner.cursors(stream_id),
    task_type text NOT NULL CHECK (task_type IN (
        'repository_review', 'backend_optimization', 'regression_test', 'patch_preparation'
    )),
    complexity text NOT NULL CHECK (complexity IN ('low','medium','high')),
    environment text NOT NULL CHECK (environment IN ('synthetic','authorized_pilot')),
    agent_major_version integer NOT NULL CHECK (agent_major_version BETWEEN 1 AND 100),
    selector_version integer NOT NULL CHECK (selector_version BETWEEN 1 AND 100),
    verification_rule_version integer NOT NULL CHECK (verification_rule_version BETWEEN 1 AND 100),
    strategy_id text NOT NULL CHECK (strategy_id IN ('inspect_first','test_first','baseline_first')),
    strategy_version integer NOT NULL CHECK (strategy_version BETWEEN 1 AND 100),
    trials bigint NOT NULL CHECK (trials BETWEEN 0 AND 9007199254740991),
    successes bigint NOT NULL CHECK (successes BETWEEN 0 AND trials),
    excluded bigint NOT NULL CHECK (excluded BETWEEN 0 AND 9007199254740991),
    PRIMARY KEY (stream_id,task_type,complexity,environment,agent_major_version,selector_version,
                 verification_rule_version,strategy_id,strategy_version)
);
ALTER TABLE learner.strategy_stats OWNER TO child_statistics_owner;
REVOKE ALL ON TABLE learner.strategy_stats FROM PUBLIC;
GRANT SELECT ON TABLE learner.strategy_stats TO child_ingest;

CREATE FUNCTION learner.adjust_strategy_stats(ev jsonb, expected_stream text, delta integer)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $stats$
DECLARE
    label text := ev->>'label';
    bin learner.strategy_stats%ROWTYPE;
    remaining_trials bigint;
    remaining_excluded bigint;
BEGIN
    IF ev->>'stream_id' IS DISTINCT FROM expected_stream
        OR label IS NULL OR label NOT IN ('success','failure','denied','unknown','cancelled','excluded')
        OR delta NOT IN (-1,1)
        OR (label='success' AND (ev->'test_passed'='true'::jsonb
            AND ev->'criteria_passed'='true'::jsonb AND ev->'security_passed'='true'::jsonb) IS NOT TRUE)
        OR (label='failure' AND (ev->'test_passed'='false'::jsonb
            OR ev->'criteria_passed'='false'::jsonb OR ev->'security_passed'='false'::jsonb) IS NOT TRUE)
    THEN
        RAISE check_violation USING message='INVALID_STATISTICS_CONTRIBUTION';
    END IF;
    bin := ROW(expected_stream,ev->>'task_type',ev->>'complexity',ev->>'environment',
               (ev->>'agent_major_version')::integer,(ev->>'selector_version')::integer,
               (ev->>'verification_rule_version')::integer,ev->>'strategy_id',
               (ev->>'strategy_version')::integer,
               (label IN ('success','failure'))::integer,(label='success')::integer,
               (label NOT IN ('success','failure'))::integer);
    IF delta=1 THEN
        INSERT INTO learner.strategy_stats AS counts SELECT bin.*
        ON CONFLICT ON CONSTRAINT strategy_stats_pkey DO UPDATE SET
            trials=counts.trials+EXCLUDED.trials,
            successes=counts.successes+EXCLUDED.successes,
            excluded=counts.excluded+EXCLUDED.excluded;
    ELSE
        UPDATE learner.strategy_stats s SET
            trials=s.trials-bin.trials,
            successes=s.successes-bin.successes,
            excluded=s.excluded-bin.excluded
        WHERE (s.stream_id,s.task_type,s.complexity,s.environment,s.agent_major_version,
               s.selector_version,s.verification_rule_version,s.strategy_id,s.strategy_version)
            = (bin.stream_id,bin.task_type,bin.complexity,bin.environment,bin.agent_major_version,
               bin.selector_version,bin.verification_rule_version,bin.strategy_id,bin.strategy_version)
        RETURNING s.trials,s.excluded INTO remaining_trials,remaining_excluded;
        IF NOT FOUND THEN
            RAISE check_violation USING message='MISSING_STATISTICS_CONTRIBUTION';
        END IF;
        IF remaining_trials=0 AND remaining_excluded=0 THEN
            DELETE FROM learner.strategy_stats s
            WHERE (s.stream_id,s.task_type,s.complexity,s.environment,s.agent_major_version,
                   s.selector_version,s.verification_rule_version,s.strategy_id,s.strategy_version)
                = (bin.stream_id,bin.task_type,bin.complexity,bin.environment,bin.agent_major_version,
                   bin.selector_version,bin.verification_rule_version,bin.strategy_id,bin.strategy_version);
        END IF;
    END IF;
END $stats$;
ALTER FUNCTION learner.adjust_strategy_stats(jsonb,text,integer) OWNER TO child_statistics_owner;
REVOKE ALL ON FUNCTION learner.adjust_strategy_stats(jsonb,text,integer) FROM PUBLIC;

CREATE FUNCTION learner.refresh_strategy_stats()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $refresh$
DECLARE
    origin_stream text;
    deleted boolean;
BEGIN
    SELECT stream_id,tombstoned INTO STRICT origin_stream,deleted FROM learner.origins
    WHERE event_id = CASE WHEN TG_OP='DELETE' THEN OLD.origin_event_id ELSE NEW.origin_event_id END;
    IF TG_OP IN ('UPDATE','DELETE') THEN
        PERFORM learner.adjust_strategy_stats(OLD.event,origin_stream,-1);
    END IF;
    IF TG_OP IN ('INSERT','UPDATE') THEN
        IF deleted THEN
            RAISE check_violation USING message='TOMBSTONED_STATISTICS_CONTRIBUTION';
        END IF;
        PERFORM learner.adjust_strategy_stats(NEW.event,origin_stream,1);
    END IF;
    RETURN NULL;
END $refresh$;
ALTER FUNCTION learner.refresh_strategy_stats() OWNER TO child_statistics_owner;
REVOKE ALL ON FUNCTION learner.refresh_strategy_stats() FROM PUBLIC;

-- Block only isolated learner writes during upgrade; never miss an in-flight contribution.
LOCK TABLE learner.contributions IN SHARE ROW EXCLUSIVE MODE;
DO $backfill$
BEGIN
    PERFORM learner.adjust_strategy_stats(c.event,o.stream_id,1)
    FROM learner.contributions c JOIN learner.origins o ON o.event_id=c.origin_event_id
    WHERE NOT o.tombstoned;
END $backfill$;

CREATE TRIGGER refresh_strategy_stats AFTER INSERT OR UPDATE OF event OR DELETE
    ON learner.contributions FOR EACH ROW EXECUTE FUNCTION learner.refresh_strategy_stats();
