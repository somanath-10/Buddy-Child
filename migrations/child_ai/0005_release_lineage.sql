-- Bind releases to their evaluated data and record a rewritten producer history.
ALTER TABLE learner.quarantine DROP CONSTRAINT quarantine_code_check;
ALTER TABLE learner.quarantine ADD CONSTRAINT quarantine_code_check CHECK (code IN (
    'INVALID_ENVELOPE','IDENTITY_CONFLICT','INVALID_LINEAGE','INVALID_PAGE','LINEAGE_MISMATCH'
));

ALTER TABLE learner.shadow_candidates DROP CONSTRAINT shadow_candidates_gate_reason_check;
ALTER TABLE learner.shadow_candidates ADD CONSTRAINT shadow_candidates_gate_reason_check
    CHECK (gate_reason IN ('clear','incompatible_version','snapshot_mismatch','dataset_drift',
        'weak_evidence','weaker_than_baseline'));

CREATE OR REPLACE FUNCTION learner.bound_candidate_evidence() RETURNS trigger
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
        -- The evaluated dataset must rebuild this exact model, not merely be a good dataset.
        IF jsonb_typeof(item->'dataset_state_sha256') IS DISTINCT FROM 'string'
            OR (NEW.gate_reason='clear' AND item->'dataset_state_sha256'<>manifest->'state_sha256')
            OR (NEW.gate_reason='snapshot_mismatch'
                AND item->'dataset_state_sha256'=manifest->'state_sha256')
        THEN RAISE check_violation USING MESSAGE='RELEASE_EVIDENCE_MISMATCH'; END IF;
        IF NEW.gate_reason<>'clear' THEN NEW.status:='REJECTED'; END IF;
        RETURN NEW;
    END
$bound$;

CREATE OR REPLACE FUNCTION learner.review_candidate(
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
                -- Candidates recorded before this check carry no rebuilt state: resubmit them.
                OR NOT EXISTS (
                    SELECT FROM learner.snapshot_versions v WHERE v.learner_version=candidate.learner_version
                        AND candidate.evidence::jsonb->'dataset_state_sha256'=v.manifest::jsonb->'state_sha256'
                )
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
