-- Only exact reviewed candidates may back the P11 private L0 advice surface.
DO $role$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='child_release_owner') THEN
        CREATE ROLE child_release_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='child_release_reviewer') THEN
        CREATE ROLE child_release_reviewer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
END $role$;

GRANT USAGE ON SCHEMA learner TO child_release_owner,child_release_reviewer;
GRANT SELECT ON learner.snapshot_versions,learner.snapshot_pointer TO child_release_owner;
GRANT EXECUTE ON FUNCTION learner.activate_snapshot(text,bigint) TO child_release_owner;
GRANT EXECUTE ON FUNCTION learner.observe_snapshot(text,bigint),learner.read_snapshot()
    TO child_release_reviewer;
REVOKE EXECUTE ON FUNCTION learner.activate_snapshot(text,bigint),learner.observe_snapshot(text,bigint)
    FROM child_snapshot_writer;

CREATE TABLE learner.shadow_candidates (
    candidate_id text PRIMARY KEY CHECK (candidate_id ~ '^candidate_[0-9a-f]{64}$'),
    learner_version text NOT NULL REFERENCES learner.snapshot_versions(learner_version),
    evidence text NOT NULL CHECK (octet_length(evidence) BETWEEN 2 AND 16384),
    evidence_digest text NOT NULL CHECK (
        evidence_digest=encode(sha256(convert_to(evidence,'UTF8')),'hex')
        AND candidate_id='candidate_'||evidence_digest
    ),
    gate_reason text NOT NULL CHECK (gate_reason IN (
        'clear','incompatible_version','dataset_drift','weak_evidence','weaker_than_baseline'
    )),
    status text NOT NULL DEFAULT 'CANDIDATE'
        CHECK (status IN ('CANDIDATE','SHADOW_ACTIVE','REJECTED','RETIRED')),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE UNIQUE INDEX one_active_l0_candidate ON learner.shadow_candidates(status)
    WHERE status='SHADOW_ACTIVE';

CREATE TABLE learner.shadow_reviews (
    approval_id uuid PRIMARY KEY CHECK (approval_id<>'00000000-0000-0000-0000-000000000000'),
    candidate_id text NOT NULL REFERENCES learner.shadow_candidates(candidate_id),
    evidence_digest text NOT NULL CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
    previous_candidate text REFERENCES learner.shadow_candidates(candidate_id),
    operation text NOT NULL CHECK (operation IN ('approve','reject','rollback')),
    expected_generation bigint NOT NULL CHECK (expected_generation>=0),
    activation_generation bigint CHECK (activation_generation>=0),
    reviewed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK ((operation='reject')=(activation_generation IS NULL))
);
CREATE INDEX shadow_review_generation ON learner.shadow_reviews(candidate_id,activation_generation)
    WHERE activation_generation IS NOT NULL;

ALTER TABLE learner.shadow_candidates OWNER TO child_release_owner;
ALTER TABLE learner.shadow_reviews OWNER TO child_release_owner;
GRANT SELECT ON learner.shadow_candidates,learner.shadow_reviews TO child_release_reviewer;
GRANT SELECT ON learner.shadow_candidates TO child_snapshot_writer;
GRANT INSERT (candidate_id,learner_version,evidence,evidence_digest,gate_reason)
    ON learner.shadow_candidates TO child_snapshot_writer;
GRANT SELECT ON learner.shadow_candidates,learner.shadow_reviews TO child_snapshot_owner;
GRANT SELECT ON learner.snapshot_pointer TO child_release_reviewer;

CREATE FUNCTION learner.bound_candidate_evidence() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $bound$
    DECLARE
        item jsonb := NEW.evidence::jsonb;
        manifest jsonb;
    BEGIN
        SELECT v.manifest::jsonb INTO STRICT manifest FROM learner.snapshot_versions v
            WHERE v.learner_version=NEW.learner_version;
        IF jsonb_typeof(item) IS DISTINCT FROM 'object'
            OR item->>'environment' IS DISTINCT FROM 'offline_synthetic_L0'
            OR item->>'learner_version' IS DISTINCT FROM NEW.learner_version
            OR item->>'gate_reason' IS DISTINCT FROM NEW.gate_reason
            OR item->'code_sha256' IS DISTINCT FROM manifest->'code_sha256'
            OR item->'config_sha256' IS DISTINCT FROM manifest->'config_sha256'
            OR item->'schema_sha256' IS DISTINCT FROM manifest->'schema_sha256'
            OR item->'snapshot_data_sha256' IS DISTINCT FROM manifest->'data_sha256'
            OR item->'snapshot_state_sha256' IS DISTINCT FROM manifest->'state_sha256'
            OR item->'strategy_catalog_version' IS DISTINCT FROM manifest->'strategy_catalog_version'
        THEN RAISE check_violation USING MESSAGE='RELEASE_EVIDENCE_MISMATCH'; END IF;
        IF NEW.gate_reason<>'clear' THEN NEW.status:='REJECTED'; END IF;
        RETURN NEW;
    END
$bound$;
ALTER FUNCTION learner.bound_candidate_evidence() OWNER TO child_release_owner;
REVOKE ALL ON FUNCTION learner.bound_candidate_evidence() FROM PUBLIC;
CREATE TRIGGER bind_shadow_candidate BEFORE INSERT ON learner.shadow_candidates
    FOR EACH ROW EXECUTE FUNCTION learner.bound_candidate_evidence();

CREATE FUNCTION learner.review_candidate(
    p_candidate text,p_digest text,p_approval uuid,p_operation text,p_generation bigint
) RETURNS TABLE(learner_version text,generation bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $review$
    DECLARE
        candidate learner.shadow_candidates%ROWTYPE;
        receipt learner.shadow_reviews%ROWTYPE;
        prior text;
        current_gen bigint;
        next_gen bigint;
    BEGIN
        IF p_candidate IS NULL OR p_digest IS NULL OR p_approval IS NULL
            OR p_operation IS NULL OR p_operation NOT IN ('approve','reject','rollback')
            OR p_generation IS NULL OR p_generation<0
        THEN RAISE check_violation USING MESSAGE='RELEASE_REVIEW_REQUIRED'; END IF;

        PERFORM pg_advisory_xact_lock(719830,11);
        SELECT c.* INTO candidate FROM learner.shadow_candidates c
            WHERE c.candidate_id=p_candidate FOR UPDATE;
        IF NOT FOUND OR candidate.evidence_digest<>p_digest THEN
            RAISE check_violation USING MESSAGE='RELEASE_EVIDENCE_MISMATCH';
        END IF;
        SELECT r.* INTO receipt FROM learner.shadow_reviews r WHERE r.approval_id=p_approval;
        IF FOUND THEN
            IF (receipt.candidate_id,receipt.evidence_digest,receipt.operation,
                receipt.expected_generation) IS DISTINCT FROM
                (p_candidate,p_digest,p_operation,p_generation)
            THEN RAISE check_violation USING MESSAGE='RELEASE_REVIEW_CONFLICT'; END IF;
            RETURN QUERY SELECT candidate.learner_version,receipt.activation_generation;
            RETURN;
        END IF;

        SELECT p.generation INTO STRICT current_gen
            FROM learner.snapshot_pointer p WHERE p.slot;
        IF p_generation<>current_gen THEN
            RAISE check_violation USING MESSAGE='RELEASE_GENERATION_CONFLICT';
        END IF;
        SELECT c.candidate_id INTO prior FROM learner.shadow_candidates c WHERE c.status='SHADOW_ACTIVE';
        IF p_operation='reject' THEN
            IF candidate.status<>'CANDIDATE' THEN
                RAISE check_violation USING MESSAGE='RELEASE_NOT_PENDING';
            END IF;
            UPDATE learner.shadow_candidates SET status='REJECTED' WHERE candidate_id=p_candidate;
        ELSE
            IF candidate.gate_reason<>'clear'
                OR (p_operation='approve' AND candidate.status<>'CANDIDATE')
                OR (p_operation='rollback' AND (
                    candidate.status<>'RETIRED' OR NOT EXISTS (
                        SELECT FROM learner.shadow_reviews WHERE candidate_id=p_candidate
                            AND operation='approve' AND activation_generation IS NOT NULL
                    )
                ))
                OR NOT EXISTS (
                    SELECT FROM learner.snapshot_versions v WHERE v.learner_version=candidate.learner_version
                        AND v.data_as_of <= clock_timestamp()
                        AND v.data_as_of >= clock_timestamp()-interval '24 hours'
                )
            THEN RAISE check_violation USING MESSAGE='RELEASE_BLOCKED'; END IF;

            next_gen:=learner.activate_snapshot(candidate.learner_version,p_generation);
            -- A same-version release must also receive a fresh post-commit
            -- availability receipt: a previously open P10 model is not an L0 approval.
            IF next_gen=current_gen THEN
                next_gen:=learner.refresh_release_activation(candidate.learner_version,p_generation);
            END IF;
            UPDATE learner.shadow_candidates SET status='RETIRED' WHERE status='SHADOW_ACTIVE';
            UPDATE learner.shadow_candidates SET status='SHADOW_ACTIVE' WHERE candidate_id=p_candidate;
        END IF;
        INSERT INTO learner.shadow_reviews(approval_id,candidate_id,evidence_digest,previous_candidate,
            operation,expected_generation,activation_generation)
        VALUES(p_approval,p_candidate,p_digest,prior,p_operation,p_generation,next_gen);
        RETURN QUERY SELECT candidate.learner_version,next_gen;
    END
$review$;

-- A version can be reused by a distinct reviewed candidate; bind the release,
-- not just the model version, to a fresh PostgreSQL activation generation.
CREATE FUNCTION learner.refresh_release_activation(p_version text,p_generation bigint)
    RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $refresh$
    BEGIN
        UPDATE learner.snapshot_pointer SET generation=generation+1,
            activation_xid=pg_current_xact_id(),available_at=NULL
        WHERE slot AND generation=p_generation AND learner_version=p_version;
        IF NOT FOUND THEN RAISE check_violation USING MESSAGE='RELEASE_GENERATION_CONFLICT'; END IF;
        RETURN p_generation+1;
    END
$refresh$;
ALTER FUNCTION learner.refresh_release_activation(text,bigint) OWNER TO child_snapshot_owner;
REVOKE ALL ON FUNCTION learner.refresh_release_activation(text,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION learner.refresh_release_activation(text,bigint) TO child_release_owner;

ALTER FUNCTION learner.review_candidate(text,text,uuid,text,bigint) OWNER TO child_release_owner;
REVOKE ALL ON FUNCTION learner.review_candidate(text,text,uuid,text,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION learner.review_candidate(text,text,uuid,text,bigint) TO child_release_reviewer;

CREATE OR REPLACE FUNCTION learner.read_snapshot()
    RETURNS TABLE(learner_version text,manifest text,manifest_digest text,
                  data_as_of timestamptz,available_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $read$
        SELECT s.learner_version,s.manifest,s.manifest_digest,s.data_as_of,p.available_at
        FROM learner.snapshot_pointer p JOIN learner.snapshot_versions s USING(learner_version)
        JOIN learner.shadow_candidates c ON c.learner_version=s.learner_version
            AND c.status='SHADOW_ACTIVE' AND c.gate_reason='clear'
        WHERE p.slot AND p.available_at IS NOT NULL AND p.available_at>=s.data_as_of
            AND learner.snapshot_covers_reviews(s.manifest::jsonb)
            AND EXISTS (
                SELECT FROM learner.shadow_reviews r WHERE r.candidate_id=c.candidate_id
                    AND r.evidence_digest=c.evidence_digest AND r.activation_generation=p.generation
                    AND r.operation IN ('approve','rollback')
            )
$read$;
