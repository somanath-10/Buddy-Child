from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import JSON, bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.conversation.schemas import (
    ConversationMessage,
    ConversationSummary,
    IntentDraft,
    IntentProposal,
)
from buddy.model_gateway.budgets import MAX_PROVIDER_TIMEOUT_SECONDS

COLUMNS = "id, project_id, actor_id, owner_message_id, source_suggestion_id, source_ref, intent, target, criteria, constraints, ambiguities, confidence, version, status"

# How long one keyed draft attempt owns its claim. Well beyond the whole model gateway
# deadline (two provider timeouts), so only an attempt whose process stopped loses it.
# Keep in step with migration 0033, which leases claims left unsettled before it.
DRAFT_CLAIM_LEASE_SECONDS = MAX_PROVIDER_TIMEOUT_SECONDS * 10


@dataclass(frozen=True)
class DraftClaim:
    draft_id: UUID
    request_digest: str
    acquired: bool
    failure_code: str | None = None
    # The attempt that holds the lease; it fences every later write for this claim.
    attempt_id: UUID | None = None


class ConversationRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def claim_draft_request(
        self, project_id: UUID, actor_id: UUID, key_digest: str, request_digest: str, draft_id: UUID
    ) -> DraftClaim:
        """Claim a key for a new attempt, or take over the same request's expired lease.

        A takeover keeps the claim's draft ID, so one key never yields two drafts, and gets a
        new attempt ID; the earlier attempt can then neither commit nor settle the claim.
        """
        params = {
            "p": project_id,
            "a": actor_id,
            "key": key_digest,
            "digest": request_digest,
            "id": draft_id,
            "attempt": draft_id,
            "lease": DRAFT_CLAIM_LEASE_SECONDS,
        }
        inserted = await self._connection.execute(
            text("""
                INSERT INTO conversation.draft_request_keys
                    (project_id, actor_id, key_digest, request_digest, draft_id,
                     attempt_id, lease_until)
                VALUES (:p, :a, :key, :digest, :id,
                        :attempt, statement_timestamp() + make_interval(secs => :lease))
                ON CONFLICT (project_id, actor_id, key_digest) DO NOTHING
                RETURNING draft_id
            """),
            params,
        )
        if inserted.scalar_one_or_none() is not None:
            return DraftClaim(draft_id, request_digest, True, attempt_id=draft_id)
        # Separate READ COMMITTED statements observe the winning insert, even after a race.
        # A settled claim (draft committed or failure recorded) has no lease and is never
        # taken over. Of two racing takeovers, the second re-checks the renewed lease and fails.
        # A binary from before 0033 commits a draft without clearing the lease that the
        # upgrade gave its claim, so a committed draft also rules out a takeover.
        takeover = uuid4()
        taken = await self._connection.execute(
            text("""
                UPDATE conversation.draft_request_keys
                SET attempt_id = :attempt,
                    lease_until = statement_timestamp() + make_interval(secs => :lease)
                WHERE project_id=:p AND actor_id=:a AND key_digest=:key
                  AND request_digest=:digest AND failure_code IS NULL
                  AND lease_until IS NOT NULL AND lease_until <= statement_timestamp()
                  AND NOT EXISTS (
                      SELECT FROM conversation.intent_drafts d
                      WHERE d.id = draft_request_keys.draft_id
                  )
                RETURNING draft_id
            """),
            {**params, "attempt": takeover},
        )
        taken_draft = taken.scalar_one_or_none()
        if taken_draft is not None:
            return DraftClaim(taken_draft, request_digest, True, attempt_id=takeover)
        row = (
            (
                await self._connection.execute(
                    text("""
                SELECT draft_id, request_digest, failure_code FROM conversation.draft_request_keys
                WHERE project_id=:p AND actor_id=:a AND key_digest=:key
            """),
                    params,
                )
            )
            .mappings()
            .one()
        )
        return DraftClaim(row["draft_id"], row["request_digest"], False, row["failure_code"])

    async def settle_draft_claim(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID, attempt_id: UUID
    ) -> bool:
        """Fence: end this attempt's lease in the draft's own transaction.

        False when another attempt took the claim over; the caller must then roll back. The
        row lock also makes a concurrent takeover wait and then see the claim settled.
        """
        result = await self._connection.execute(
            text("""
                UPDATE conversation.draft_request_keys SET lease_until = NULL
                WHERE project_id=:p AND actor_id=:a AND draft_id=:id AND attempt_id=:attempt
                  AND failure_code IS NULL AND lease_until IS NOT NULL
                RETURNING draft_id
            """),
            {"p": project_id, "a": actor_id, "id": draft_id, "attempt": attempt_id},
        )
        return result.scalar_one_or_none() is not None

    async def record_draft_failure(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID, attempt_id: UUID, code: str
    ) -> None:
        """Store a dispatched model outcome for the key, only while this attempt holds it."""
        await self._connection.execute(
            text("""
                UPDATE conversation.draft_request_keys SET failure_code=:code, lease_until=NULL
                WHERE project_id=:p AND actor_id=:a AND draft_id=:id AND attempt_id=:attempt
                  AND failure_code IS NULL AND lease_until IS NOT NULL
            """),
            {"p": project_id, "a": actor_id, "id": draft_id, "attempt": attempt_id, "code": code},
        )

    async def release_draft_claim(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID, attempt_id: UUID
    ) -> None:
        """Forget this attempt's unsettled claim (no draft, no recorded model outcome)."""
        await self._connection.execute(
            text("SELECT conversation.release_draft_attempt(:p, :a, :id, :attempt)"),
            {"p": project_id, "a": actor_id, "id": draft_id, "attempt": attempt_id},
        )

    async def list_drafts(
        self, project_id: UUID, actor_id: UUID, limit: int, cursor: UUID | None
    ) -> list[IntentDraft]:
        # An unknown or foreign cursor resolves to no row, which yields an empty page.
        rows = await self._connection.execute(
            text(f"""
            SELECT {COLUMNS} FROM conversation.intent_drafts
            WHERE project_id=:p AND actor_id=:a
              AND (CAST(:cursor AS uuid) IS NULL OR (created_at,id) < (
                  SELECT c.created_at,c.id FROM conversation.intent_drafts c
                  WHERE c.id=:cursor AND c.project_id=:p AND c.actor_id=:a))
            ORDER BY created_at DESC, id DESC LIMIT :limit
            """),
            {"p": project_id, "a": actor_id, "limit": limit, "cursor": cursor},
        )
        return [IntentDraft.model_validate(dict(row)) for row in rows.mappings()]

    async def conversation_exists(self, project_id: UUID, actor_id: UUID, cid: UUID) -> bool:
        result = await self._connection.execute(
            text(
                "SELECT id FROM conversation.conversations WHERE id=:id AND project_id=:p AND actor_id=:a"
            ),
            {"id": cid, "p": project_id, "a": actor_id},
        )
        return result.scalar_one_or_none() is not None

    async def create_conversation(
        self, project_id: UUID, actor_id: UUID, cid: UUID
    ) -> ConversationSummary:
        await self._connection.execute(
            text(
                "INSERT INTO conversation.conversations (id,project_id,actor_id) VALUES (:id,:p,:a)"
            ),
            {"id": cid, "p": project_id, "a": actor_id},
        )
        return ConversationSummary(id=cid, project_id=project_id)

    async def create_message(self, message: ConversationMessage) -> None:
        await self._connection.execute(
            text("""
            INSERT INTO conversation.messages (id,conversation_id,project_id,actor_id,owner_words)
            VALUES (:id,:conversation_id,:project_id,:actor_id,:owner_words)
            """),
            message.model_dump(),
        )

    async def create_draft(
        self,
        *,
        project_id: UUID,
        actor_id: UUID,
        proposed: IntentProposal,
        owner_message_id: UUID | None,
        source_suggestion_id: UUID | None,
        source_ref: UUID | None,
        draft_id: UUID,
    ) -> IntentDraft:
        statement = text(f"""
            INSERT INTO conversation.intent_drafts
            (id,project_id,actor_id,owner_message_id,source_suggestion_id,source_ref,
             intent,target,criteria,constraints,ambiguities,confidence,status)
            VALUES (:id,:project_id,:actor_id,:msg,:suggestion,:source,
                    :intent,:target,:criteria,:constraints,:ambiguities,:confidence,:status)
            RETURNING {COLUMNS}
        """).bindparams(
            *(bindparam(key, type_=JSON) for key in ("criteria", "constraints", "ambiguities"))
        )
        result = await self._connection.execute(
            statement,
            {
                **proposed.model_dump(),
                "status": proposed.draft_status,
                "id": draft_id,
                "project_id": project_id,
                "actor_id": actor_id,
                "msg": owner_message_id,
                "suggestion": source_suggestion_id,
                "source": source_ref,
            },
        )
        return IntentDraft.model_validate(dict(result.mappings().one()))

    async def get_draft(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID
    ) -> IntentDraft | None:
        result = await self._connection.execute(
            text(
                f"SELECT {COLUMNS} FROM conversation.intent_drafts WHERE id=:id AND project_id=:p AND actor_id=:a"
            ),
            {"id": draft_id, "p": project_id, "a": actor_id},
        )
        row = result.mappings().one_or_none()
        return IntentDraft.model_validate(dict(row)) if row is not None else None

    async def freeze_draft(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID, version: int
    ) -> bool:
        result = await self._connection.execute(
            text("""
            UPDATE conversation.intent_drafts SET status='COMMITTED',version=version+1
            WHERE id=:id AND project_id=:p AND actor_id=:a AND version=:version AND status='DRAFT'
            RETURNING id
            """),
            {"id": draft_id, "p": project_id, "a": actor_id, "version": version},
        )
        return result.scalar_one_or_none() is not None

    async def edit_draft(
        self,
        project_id: UUID,
        actor_id: UUID,
        draft_id: UUID,
        version: int,
        proposed: IntentProposal,
    ) -> IntentDraft | None:
        statement = text(f"""
            UPDATE conversation.intent_drafts SET intent=:intent,target=:target,criteria=:criteria,
              constraints=:constraints,ambiguities=:ambiguities,confidence=NULL,status=:status,
              version=version+1 WHERE id=:id AND project_id=:p AND actor_id=:a AND version=:version
              AND status IN ('DRAFT','CLARIFY')
            RETURNING {COLUMNS}
        """).bindparams(
            *(bindparam(key, type_=JSON) for key in ("criteria", "constraints", "ambiguities"))
        )
        result = await self._connection.execute(
            statement,
            {
                **proposed.model_dump(),
                "status": proposed.draft_status,
                "id": draft_id,
                "p": project_id,
                "a": actor_id,
                "version": version,
            },
        )
        row = result.mappings().one_or_none()
        return IntentDraft.model_validate(dict(row)) if row is not None else None
