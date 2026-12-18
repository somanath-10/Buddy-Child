import re
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.repository import ConversationRepository
from buddy.conversation.schemas import ConversationMessage, IntentDraft, IntentProposal
from buddy.identity.repository import IdentityRepository
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import ModelGateway
from common.actor import Actor, ProjectPermission


def validate_proposal(value: object, owner_words: str) -> IntentProposal:
    proposal = IntentProposal.model_validate(value)
    if proposal.target is not None:
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_.-]*", owner_words)
        if proposal.target.casefold() not in {token.casefold() for token in tokens}:
            return IntentProposal(
                intent="clarify", ambiguities=["Which repository or topic did you mean?"]
            )
    return proposal


async def fixture_targets(conn: AsyncConnection, project_id: UUID) -> frozenset[str]:
    identity = IdentityRepository(conn)
    for alias in ("demo-a", "demo-b"):
        if await identity.mapped_project(alias) == project_id:
            return frozenset(("demo", alias))
    return frozenset()


def confirm_candidate_scope(proposal: IntentProposal, targets: frozenset[str]) -> IntentProposal:
    if (
        proposal.intent == "review_repository"
        and proposal.target is not None
        and proposal.target.casefold() not in targets
    ):
        return IntentProposal(
            intent="review_repository",
            target=proposal.target,
            criteria=proposal.criteria,
            constraints=proposal.constraints,
            ambiguities=["Repository candidate is not mapped to this project."],
        )
    return proposal


class ConversationNotFound(Exception):
    pass


async def require_owner(conn: AsyncConnection, actor: Actor, project_id: UUID) -> None:
    await IdentityRepository(conn).require_project(actor, project_id, ProjectPermission.REVIEW)


class ConversationService:
    def __init__(self, engine: AsyncEngine, model: ModelGateway) -> None:
        self._engine = engine
        self._model = model

    async def infer_draft(
        self, actor: Actor, project_id: UUID, words: str, cid: UUID | None, trace_id: UUID
    ) -> IntentDraft:
        async with self._engine.connect() as conn:
            await require_owner(conn, actor, project_id)
            if cid is not None and not await ConversationRepository(conn).conversation_exists(
                project_id, actor.id, cid
            ):
                raise ConversationNotFound

        # The model does not receive auth data or hold a database connection during inference.
        message_id, draft_id = uuid4(), uuid4()
        proposed = await self._model.generate(
            purpose="intent_draft",
            caller=Caller("conversation", "conversation", "1"),
            project_id=project_id,
            scope_id=draft_id,
            policy="private",
            owner_text=words,
            validate=lambda value: validate_proposal(value, words),
        )

        async with self._engine.begin() as conn:
            await require_owner(conn, actor, project_id)
            proposed = confirm_candidate_scope(proposed, await fixture_targets(conn, project_id))
            repo = ConversationRepository(conn)
            if cid is None:
                cid = uuid4()
                await repo.create_conversation(project_id, actor.id, cid)
            elif not await repo.conversation_exists(project_id, actor.id, cid):
                raise ConversationNotFound
            await repo.create_message(
                ConversationMessage(
                    id=message_id,
                    conversation_id=cid,
                    project_id=project_id,
                    actor_id=actor.id,
                    owner_words=words,
                )
            )
            draft = await repo.create_draft(
                project_id=project_id,
                actor_id=actor.id,
                proposed=proposed,
                owner_message_id=message_id,
                source_suggestion_id=None,
                source_ref=None,
                draft_id=draft_id,
            )
            await append_audit(
                conn,
                trace_id,
                "intent_draft_created",
                "allowed",
                actor_id=actor.id,
                project_id=project_id,
                target_id=draft.id,
            )
            return draft
