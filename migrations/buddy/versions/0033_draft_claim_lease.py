"""Lease keyed draft claims, so a claim left by a stopped process can be taken over.

Records kept, roll forward. Each keyed draft attempt now owns its claim for a bounded
lease (``attempt_id``, ``lease_until``). A retry with the same key and request may take
over an expired lease: the claim keeps its draft ID and gets a new attempt ID. Every
later write of the earlier attempt (commit, recorded failure, release) is fenced by its
attempt ID, so it can no longer commit. A settled claim (draft committed or model
outcome recorded) has no lease and is never taken over.
"""

from alembic import op

revision = "0033_draft_claim_lease"
down_revision = "0032_claim_row_security"
branch_labels = None
depends_on = None

# Keep in step with buddy.conversation.repository.DRAFT_CLAIM_LEASE_SECONDS.
_LEASE_SECONDS = 300


def upgrade() -> None:
    op.execute(f"""
        ALTER TABLE conversation.draft_request_keys
            ADD COLUMN attempt_id uuid,
            ADD COLUMN lease_until timestamptz;
        -- A claim with neither a draft nor a recorded outcome was in flight or left by a
        -- stopped process. Lease it from when it was made: an attempt still running keeps
        -- it, and one that stopped long ago can be taken over by the next retry.
        UPDATE conversation.draft_request_keys k
        SET attempt_id = k.draft_id,
            lease_until = k.created_at + make_interval(secs => {_LEASE_SECONDS})
        WHERE k.failure_code IS NULL
          AND NOT EXISTS (SELECT FROM conversation.intent_drafts d WHERE d.id = k.draft_id);
        -- No check ties failure_code to the lease: binaries from before 0033 record a
        -- failure without clearing it, and current code never takes over a failed claim.
        ALTER TABLE conversation.draft_request_keys
            ADD CONSTRAINT draft_request_keys_leased_attempt
                CHECK (lease_until IS NULL OR attempt_id IS NOT NULL);
        GRANT INSERT (attempt_id, lease_until), UPDATE (attempt_id, lease_until)
            ON conversation.draft_request_keys TO buddy_gateway;

        -- Like release_draft_claim (0024), but only for the attempt that holds the lease, so
        -- an attempt that was taken over cannot remove its successor's claim.
        CREATE FUNCTION conversation.release_draft_attempt(
            p_project uuid, p_actor uuid, p_draft uuid, p_attempt uuid
        )
        RETURNS void
        LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path = pg_catalog
        AS $body$
            DELETE FROM conversation.draft_request_keys k
            WHERE k.project_id = p_project AND k.actor_id = p_actor AND k.draft_id = p_draft
              AND k.attempt_id = p_attempt AND k.lease_until IS NOT NULL
              AND k.failure_code IS NULL
              AND NOT EXISTS (SELECT FROM conversation.intent_drafts d WHERE d.id = p_draft)
        $body$;
        ALTER FUNCTION conversation.release_draft_attempt(uuid, uuid, uuid, uuid)
            OWNER TO buddy_conversation_owner;
        REVOKE ALL ON FUNCTION conversation.release_draft_attempt(uuid, uuid, uuid, uuid)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION conversation.release_draft_attempt(uuid, uuid, uuid, uuid)
            TO buddy_gateway;
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Preserve draft request claims and their leases to avoid duplicate model work; roll forward"
    )
