"""Reviewed immutable corrections and authenticated archive checkpoint receipts."""

from alembic import op

revision = "0011_reviewed_learning"
down_revision = "0010_learning_boundary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _reviews()
    _archives()


def _reviews() -> None:
    op.execute("""
        CREATE TABLE verification.outcome_reviews (
            outcome_id uuid NOT NULL,
            original_event_id text NOT NULL
                REFERENCES learning.experience_outbox(event_id),
            correction_revision integer NOT NULL CHECK (correction_revision BETWEEN 1 AND 10000),
            event_id text NOT NULL UNIQUE REFERENCES learning.experience_outbox(event_id),
            reason text NOT NULL CHECK (reason IN (
                'verified_regression','label_error','owner_feedback','retention','authorized_deletion')),
            evidence_digest text NOT NULL CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
            reviewed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY(outcome_id,correction_revision)
        );
        ALTER TABLE verification.outcome_reviews OWNER TO buddy_verification_owner;
        GRANT USAGE ON SCHEMA verification TO buddy_learning_owner;
        GRANT SELECT,INSERT ON verification.outcome_reviews TO buddy_learning_owner;

        CREATE FUNCTION learning.review_outcome(p_original text,p_revision integer,
            p_reason text,p_evidence text,p_test boolean,p_criteria boolean,p_security boolean)
            RETURNS TABLE(seq bigint,canonical_json text,digest text)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $review$
        DECLARE
            request learning.requests%ROWTYPE;
            stream learning.experience_streams%ROWTYPE;
            head learning.experience_outbox%ROWTYPE;
            event jsonb;
            eid text;
            encoded text;
            label text;
            kind text := 'correction';
            duplicate record;
        BEGIN
            IF p_original IS NULL OR p_original !~ '^event_[0-9a-f]{32}$'
                OR p_revision IS NULL OR p_revision NOT BETWEEN 1 AND 10000
                OR p_evidence IS NULL OR p_evidence !~ '^[0-9a-f]{64}$'
                OR p_reason IS NULL THEN
                RAISE check_violation USING MESSAGE='INVALID_REVIEW';
            END IF;
            CASE p_reason
                WHEN 'verified_regression' THEN
                    IF (p_test IS FALSE OR p_criteria IS FALSE OR p_security IS FALSE) IS NOT TRUE
                    THEN RAISE check_violation USING MESSAGE='INVALID_REVIEW'; END IF;
                    label := 'failure';
                WHEN 'label_error' THEN
                    IF (p_test AND p_criteria AND p_security) IS TRUE THEN
                        label := 'success';
                    ELSIF (p_test IS FALSE OR p_criteria IS FALSE OR p_security IS FALSE) IS TRUE THEN
                        label := 'failure';
                    ELSE RAISE check_violation USING MESSAGE='INVALID_REVIEW';
                    END IF;
                WHEN 'owner_feedback' THEN label := 'unknown';
                WHEN 'retention','authorized_deletion' THEN kind := 'tombstone';
                ELSE RAISE check_violation USING MESSAGE='INVALID_REVIEW';
            END CASE;
            IF p_reason IN ('owner_feedback','retention','authorized_deletion')
                AND (p_test IS NOT NULL OR p_criteria IS NOT NULL OR p_security IS NOT NULL) THEN
                RAISE check_violation USING MESSAGE='INVALID_REVIEW';
            END IF;

            SELECT r.* INTO request FROM learning.requests r
                JOIN learning.experience_outbox o ON o.event_id=r.event_id
                WHERE r.event_id=p_original AND r.status='PUBLISHED'
                    AND o.outcome_id=r.outcome_id AND o.stream_id=r.stream_id
                    AND o.event_type='verified_outcome' AND o.correction_revision=0;
            IF NOT FOUND THEN RAISE check_violation USING MESSAGE='ORIGINAL_REQUIRED'; END IF;
            SELECT s.* INTO STRICT stream FROM learning.experience_streams s
                WHERE s.stream_id=request.stream_id FOR UPDATE;

            -- Exact repeat returns the historical receipt even after a tombstone.
            SELECT r.reason,r.evidence_digest,o.seq,o.canonical_json,o.digest
                INTO duplicate FROM verification.outcome_reviews r
                JOIN learning.experience_outbox o ON o.event_id=r.event_id
                WHERE r.outcome_id=request.outcome_id AND r.correction_revision=p_revision;
            IF FOUND THEN
                IF (duplicate.reason,duplicate.evidence_digest) IS DISTINCT FROM (p_reason,p_evidence)
                    OR (duplicate.canonical_json::jsonb->>'test_passed')::boolean IS DISTINCT FROM p_test
                    OR (duplicate.canonical_json::jsonb->>'criteria_passed')::boolean IS DISTINCT FROM p_criteria
                    OR (duplicate.canonical_json::jsonb->>'security_passed')::boolean IS DISTINCT FROM p_security
                THEN RAISE check_violation USING MESSAGE='REVIEW_CONFLICT';
                END IF;
                RETURN QUERY SELECT duplicate.seq,duplicate.canonical_json,duplicate.digest;
                RETURN;
            END IF;
            SELECT o.* INTO STRICT head FROM learning.experience_outbox o
                WHERE o.outcome_id=request.outcome_id
                ORDER BY o.correction_revision DESC LIMIT 1;
            IF head.event_type='tombstone' THEN
                RAISE check_violation USING MESSAGE='OUTCOME_REMOVED';
            END IF;
            IF p_revision<>head.correction_revision+1 THEN
                RAISE check_violation USING MESSAGE='REVIEW_REVISION';
            END IF;

            eid := 'event_'||replace(gen_random_uuid()::text,'-','');
            event := jsonb_build_object('schema_version',2,'event_id',eid,
                'stream_id',stream.stream_id,'seq',stream.high_watermark+1,
                'occurred_at',to_char(statement_timestamp() AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                'outcome_opaque_id',request.outcome_opaque_id,'event_type',kind,
                'original_event_id',p_original,'correction_revision',p_revision,'reason',p_reason);
            IF kind='correction' THEN
                event := event||jsonb_build_object(
                    'verification_rule_version',request.fields->'verification_rule_version',
                    'label',label,'test_passed',p_test,'criteria_passed',p_criteria,
                    'security_passed',p_security);
            END IF;
            encoded := learning.canonical(event);
            PERFORM learning.append_event(request.outcome_id,encoded);
            INSERT INTO verification.outcome_reviews(outcome_id,original_event_id,
                correction_revision,event_id,reason,evidence_digest)
            VALUES (request.outcome_id,p_original,p_revision,eid,p_reason,p_evidence);
            RETURN QUERY SELECT o.seq,o.canonical_json,o.digest
                FROM learning.experience_outbox o WHERE o.event_id=eid;
        END $review$;
        ALTER FUNCTION learning.review_outcome(text,integer,text,text,boolean,boolean,boolean)
            OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.review_outcome(text,integer,text,text,boolean,boolean,boolean)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.review_outcome(text,integer,text,text,boolean,boolean,boolean)
            TO buddy_learning_reviewer;
    """)


def _archives() -> None:
    op.execute("""
        CREATE TABLE learning.archive_checkpoints (
            stream_id text NOT NULL REFERENCES learning.experience_streams(stream_id),
            through_seq bigint NOT NULL CHECK (through_seq BETWEEN 1 AND 10000),
            prefix_digest text NOT NULL CHECK (prefix_digest ~ '^[0-9a-f]{64}$'),
            blob_digest text NOT NULL CHECK (blob_digest ~ '^[0-9a-f]{64}$'),
            approval_id uuid NOT NULL UNIQUE,
            committed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY(stream_id,through_seq),
            FOREIGN KEY(stream_id,through_seq)
                REFERENCES learning.experience_outbox(stream_id,seq)
        );
        ALTER TABLE learning.archive_checkpoints OWNER TO buddy_learning_owner;
        REVOKE ALL ON learning.archive_checkpoints FROM PUBLIC;
        GRANT SELECT ON learning.archive_checkpoints TO buddy_learning_archive;

        CREATE FUNCTION learning.require_acked_prefix(p_stream text,p_through bigint)
            RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $prefix$
        DECLARE
            head bigint;
            ack bigint;
        BEGIN
            IF p_stream IS NULL OR p_stream !~ '^stream_[0-9a-f]{32}$'
                OR p_through IS NULL OR p_through NOT BETWEEN 1 AND 10000 THEN
                RAISE check_violation USING MESSAGE='INVALID_CHECKPOINT_RANGE';
            END IF;
            SELECT s.high_watermark INTO head FROM learning.experience_streams s
                WHERE s.stream_id=p_stream FOR UPDATE;
            SELECT min(d.through_seq) INTO ack FROM learning.feed_delivery_offsets d
                WHERE d.stream_id=p_stream;
            IF head IS NULL OR ack IS NULL OR p_through>head OR p_through>ack THEN
                RAISE check_violation USING MESSAGE='CHECKPOINT_REQUIRES_ACK';
            END IF;
        END $prefix$;
        ALTER FUNCTION learning.require_acked_prefix(text,bigint) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.require_acked_prefix(text,bigint) FROM PUBLIC;

        CREATE FUNCTION learning.archivable_prefix(p_stream text,p_through bigint)
            RETURNS TABLE(seq bigint,canonical_json text,digest text)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $backup$
        BEGIN
            PERFORM learning.require_acked_prefix(p_stream,p_through);
            RETURN QUERY SELECT o.seq,o.canonical_json,o.digest
                FROM learning.experience_outbox o
                WHERE o.stream_id=p_stream AND o.seq<=p_through ORDER BY o.seq;
        END $backup$;
        ALTER FUNCTION learning.archivable_prefix(text,bigint) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.archivable_prefix(text,bigint) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.archivable_prefix(text,bigint) TO buddy_learning_archive;

        CREATE FUNCTION learning.commit_checkpoint(p_stream text,p_through bigint,
            p_prefix text,p_blob text,p_approval uuid) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $commit$
        DECLARE
            actual text;
            count_rows bigint;
            prev_floor bigint;
            prior learning.archive_checkpoints%ROWTYPE;
        BEGIN
            PERFORM learning.require_acked_prefix(p_stream,p_through);
            SELECT c.* INTO prior FROM learning.archive_checkpoints c
                WHERE c.stream_id=p_stream AND c.through_seq=p_through;
            IF FOUND THEN
                IF (prior.prefix_digest,prior.blob_digest,prior.approval_id)
                    IS DISTINCT FROM (p_prefix,p_blob,p_approval) THEN
                    RAISE check_violation USING MESSAGE='CHECKPOINT_CONFLICT';
                END IF;
                RETURN;
            END IF;
            IF p_blob IS NULL OR p_blob !~ '^[0-9a-f]{64}$' OR p_approval IS NULL
                OR p_approval='00000000-0000-0000-0000-000000000000'::uuid THEN
                RAISE check_violation USING MESSAGE='CHECKPOINT_REVIEW_REQUIRED';
            END IF;
            SELECT s.retention_floor INTO STRICT prev_floor
                FROM learning.experience_streams s WHERE s.stream_id=p_stream;
            SELECT count(*),encode(sha256(convert_to(string_agg(o.canonical_json,chr(10)
                ORDER BY o.seq),'UTF8')),'hex') INTO count_rows,actual
                FROM learning.experience_outbox o WHERE o.stream_id=p_stream AND o.seq<=p_through;
            IF p_through<=prev_floor OR count_rows<>p_through OR actual IS DISTINCT FROM p_prefix THEN
                RAISE check_violation USING MESSAGE='CHECKPOINT_PREFIX_MISMATCH';
            END IF;
            INSERT INTO learning.archive_checkpoints(stream_id,through_seq,prefix_digest,
                blob_digest,approval_id) VALUES(p_stream,p_through,p_prefix,p_blob,p_approval);
            -- Local phase implements a replay floor, not physical deletion.
            UPDATE learning.experience_streams SET retention_floor=p_through WHERE stream_id=p_stream;
        END $commit$;
        ALTER FUNCTION learning.commit_checkpoint(text,bigint,text,text,uuid) OWNER TO buddy_learning_owner;
        REVOKE ALL ON FUNCTION learning.commit_checkpoint(text,bigint,text,text,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION learning.commit_checkpoint(text,bigint,text,text,uuid)
            TO buddy_learning_archive;
    """)


def downgrade() -> None:
    raise RuntimeError("P09 rollback must retain audited reviews and archive receipts")
