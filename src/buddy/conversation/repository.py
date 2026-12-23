from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import JSON, bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.conversation.schemas import (
    ConversationMessage,
    ConversationSummary,
    IntentDraft,
    IntentProposal,
)

COLUMNS = "id, project_id, actor_id, owner_message_id, source_suggestion_id, source_ref, intent, target, criteria, constraints, ambiguities, confidence, version, status"


@dataclass(frozen=True)
class DraftClaim:
    draft_id: UUID
    request_digest: str
    acquired: bool
    failure_code: str | None = None


class ConversationRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def claim_draft_request(
        self, project_id: UUID, actor_id: UUID, key_digest: str, request_digest: str, draft_id: UUID
    ) -> DraftClaim:
        params = {
            "p": project_id,
            "a": actor_id,
            "key": key_digest,
            "digest": request_digest,
            "id": draft_id,
        }
        inserted = await self._connection.execute(
            text("""
                INSERT INTO conversation.draft_request_keys
                    (project_id, actor_id, key_digest, request_digest, draft_id)
                VALUES (:p, :a, :key, :digest, :id)
                ON CONFLICT (project_id, actor_id, key_digest) DO NOTHING
                RETURNING draft_id
            """),
            params,
        )
        if inserted.scalar_one_or_none() is not None:
            return DraftClaim(draft_id, request_digest, True)
        # A separate READ COMMITTED statement observes the winning insert, even after a race.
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

    async def record_draft_failure(
        self, project_id: UUID, actor_id: UUID, draft_id: UUID, code: str
    ) -> None:
        await self._connection.execute(
            text("""
                UPDATE conversation.draft_request_keys SET failure_code=:code
                WHERE project_id=:p AND actor_id=:a AND draft_id=:id AND failure_code IS NULL
            """),
            {"p": project_id, "a": actor_id, "id": draft_id, "code": code},
        )

    async def release_draft_claim(self, project_id: UUID, actor_id: UUID, draft_id: UUID) -> None:
        """Forget an unsettled claim (no draft, no recorded model outcome); the key stays usable."""
        await self._connection.execute(
            text("SELECT conversation.release_draft_claim(:p, :a, :id)"),
            {"p": project_id, "a": actor_id, "id": draft_id},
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
