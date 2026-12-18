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


class ConversationRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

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
