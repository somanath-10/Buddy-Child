-- Snapshot data and the activation pointer are separate; neither is advice state.
DO $role$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='child_snapshot_owner') THEN
        CREATE ROLE child_snapshot_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
END $role$;
GRANT USAGE ON SCHEMA learner TO child_snapshot_owner;
GRANT SELECT (stream_id,seq,kind) ON learner.receipts TO child_snapshot_owner;

CREATE TABLE learner.snapshot_versions (
    learner_version text PRIMARY KEY CHECK (learner_version ~ '^beta_v1_[0-9a-f]{64}$'),
    manifest text NOT NULL CHECK (octet_length(manifest) BETWEEN 2 AND 8388608),
    manifest_digest text NOT NULL CHECK (
        manifest_digest=encode(sha256(convert_to(manifest,'UTF8')),'hex')
        AND learner_version='beta_v1_'||manifest_digest
    ),
    data_as_of timestamptz NOT NULL
);
CREATE TABLE learner.snapshot_pointer (
    slot boolean PRIMARY KEY DEFAULT true CHECK (slot),
    generation bigint NOT NULL DEFAULT 0 CHECK (generation>=0),
    learner_version text REFERENCES learner.snapshot_versions(learner_version),
    activation_xid xid8,
    available_at timestamptz,
    CHECK ((learner_version IS NULL)=(activation_xid IS NULL)),
    CHECK (available_at IS NULL OR learner_version IS NOT NULL)
);
INSERT INTO learner.snapshot_pointer(slot) VALUES (true);
ALTER TABLE learner.snapshot_versions OWNER TO child_snapshot_owner;
ALTER TABLE learner.snapshot_pointer OWNER TO child_snapshot_owner;

CREATE INDEX learner_review_watermarks ON learner.receipts(stream_id,seq DESC)
    WHERE kind IN ('correction','tombstone');

CREATE FUNCTION learner.snapshot_covers_reviews(p_manifest jsonb) RETURNS boolean
    LANGUAGE sql STABLE STRICT SET search_path=pg_catalog AS $safe$
    SELECT NOT EXISTS (
        SELECT FROM (
            SELECT stream_id,max(seq) AS seq FROM learner.receipts
            WHERE kind IN ('correction','tombstone') GROUP BY stream_id
        ) recent
        JOIN LATERAL (
            SELECT (w->>'seq')::bigint AS seq FROM jsonb_array_elements(p_manifest->'watermarks') w
            WHERE w->>'stream_id'=recent.stream_id
        ) included ON recent.seq>included.seq
    )
$safe$;

CREATE FUNCTION learner.activate_snapshot(p_version text,p_expected bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $activate$
    DECLARE
        candidate jsonb;
        pointer learner.snapshot_pointer%ROWTYPE;
    BEGIN
        SELECT p.* INTO STRICT pointer FROM learner.snapshot_pointer p WHERE p.slot FOR UPDATE;
        IF pointer.generation IS DISTINCT FROM p_expected THEN
            RAISE check_violation USING MESSAGE='SNAPSHOT_GENERATION_CONFLICT';
        END IF;
        SELECT v.manifest::jsonb INTO candidate FROM learner.snapshot_versions v
            WHERE v.learner_version=p_version;
        IF candidate IS NULL OR NOT learner.snapshot_covers_reviews(candidate) THEN
            RAISE check_violation USING MESSAGE='SNAPSHOT_UNSAFE';
        END IF;
        IF pointer.learner_version=p_version THEN RETURN pointer.generation; END IF;
        UPDATE learner.snapshot_pointer SET generation=pointer.generation+1,
            learner_version=p_version,activation_xid=pg_current_xact_id(),available_at=NULL
            WHERE slot;
        RETURN pointer.generation+1;
    END
$activate$;

CREATE FUNCTION learner.observe_snapshot(p_version text,p_generation bigint) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $observe$
    BEGIN
        -- A committed pointer must be visible to a DIFFERENT transaction.
        -- Prove original activation was committed before recording availability.
        UPDATE learner.snapshot_pointer SET available_at=clock_timestamp()
            WHERE slot AND generation=p_generation AND learner_version=p_version
                AND activation_xid<>pg_current_xact_id() AND available_at IS NULL;
        RETURN FOUND OR EXISTS (
            SELECT FROM learner.snapshot_pointer WHERE slot AND generation=p_generation
                AND learner_version=p_version AND available_at IS NOT NULL
        );
    END
$observe$;

CREATE FUNCTION learner.read_snapshot()
    RETURNS TABLE(learner_version text,manifest text,manifest_digest text,
                  data_as_of timestamptz,available_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $read$
        SELECT s.learner_version,s.manifest,s.manifest_digest,s.data_as_of,p.available_at
        FROM learner.snapshot_pointer p JOIN learner.snapshot_versions s USING(learner_version)
        WHERE p.slot AND p.available_at IS NOT NULL AND p.available_at>=s.data_as_of
            AND learner.snapshot_covers_reviews(s.manifest::jsonb)
$read$;

ALTER FUNCTION learner.snapshot_covers_reviews(jsonb) OWNER TO child_snapshot_owner;
ALTER FUNCTION learner.activate_snapshot(text,bigint) OWNER TO child_snapshot_owner;
ALTER FUNCTION learner.observe_snapshot(text,bigint) OWNER TO child_snapshot_owner;
ALTER FUNCTION learner.read_snapshot() OWNER TO child_snapshot_owner;
REVOKE ALL ON FUNCTION learner.snapshot_covers_reviews(jsonb),
    learner.activate_snapshot(text,bigint),learner.observe_snapshot(text,bigint),
    learner.read_snapshot() FROM PUBLIC;
GRANT USAGE ON SCHEMA learner TO child_snapshot_writer,child_advice_reader;
GRANT SELECT ON learner.cursors,learner.receipts,learner.strategy_stats,learner.snapshot_pointer
    TO child_snapshot_writer;
GRANT SELECT,INSERT ON learner.snapshot_versions TO child_snapshot_writer;
GRANT EXECUTE ON FUNCTION learner.activate_snapshot(text,bigint),
    learner.observe_snapshot(text,bigint),learner.read_snapshot() TO child_snapshot_writer;
GRANT EXECUTE ON FUNCTION learner.read_snapshot() TO child_advice_reader;
