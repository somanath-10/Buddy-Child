import asyncio
import hashlib
import json
import re
from contextlib import suppress
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.repository import ConversationRepository
from buddy.conversation.schemas import ConversationMessage, IntentDraft, IntentProposal
from buddy.identity.repository import IdentityRepository
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import CAPACITY_BUSY, GatewayError, ModelGateway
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


class DraftRequestConflict(Exception):
    pass


class DraftRequestPending(Exception):
    pass


class ConversationNotFound(Exception):
    pass


async def require_owner(conn: AsyncConnection, actor: Actor, project_id: UUID) -> None:
    await IdentityRepository(conn).require_project(actor, project_id, ProjectPermission.REVIEW)


class ConversationService:
    def __init__(self, engine: AsyncEngine, model: ModelGateway) -> None:
        self._engine = engine
        self._model = model

    async def infer_draft(
        self,
        actor: Actor,
        project_id: UUID,
        words: str,
        cid: UUID | None,
        trace_id: UUID,
        key: str | None = None,
    ) -> IntentDraft:
        draft_id = uuid4()
        async with self._engine.begin() as conn:
            await require_owner(conn, actor, project_id)
            repo = ConversationRepository(conn)
            if cid is not None and not await repo.conversation_exists(project_id, actor.id, cid):
                raise ConversationNotFound
            if key is not None:
                digest = hashlib.sha256(
                    json.dumps([str(cid) if cid else None, words], separators=(",", ":")).encode()
                ).hexdigest()
                claim = await repo.claim_draft_request(
                    project_id, actor.id, hashlib.sha256(key.encode()).hexdigest(), digest, draft_id
                )
                if not claim.acquired:
                    if claim.request_digest != digest:
                        raise DraftRequestConflict
                    if claim.failure_code is not None:
                        raise GatewayError(claim.failure_code)
                    existing = await repo.get_draft(project_id, actor.id, claim.draft_id)
                    if existing is None:
                        raise DraftRequestPending
                    return existing

        # The claim commits before inference; no auth data or DB connection goes to the model.
        try:
            return await self._prepare(actor, project_id, words, cid, trace_id, draft_id, key)
        except (Exception, asyncio.CancelledError) as error:
            if key is not None and not isinstance(error, GatewayError):
                # A database failure, a scope change or a cancellation is not the key's result.
                # Without this, every retry with the same key would stay pending for ever.
                await self._release_claim(project_id, actor.id, draft_id)
            raise

    async def _release_claim(self, project_id: UUID, actor_id: UUID, draft_id: UUID) -> None:
        # Best effort: the caller must see the original failure. The function never removes
        # a claim whose draft was committed or whose model outcome was recorded.
        with suppress(SQLAlchemyError):
            async with self._engine.begin() as conn:
                await ConversationRepository(conn).release_draft_claim(
                    project_id, actor_id, draft_id
                )

    async def _prepare(
        self,
        actor: Actor,
        project_id: UUID,
        words: str,
        cid: UUID | None,
        trace_id: UUID,
        draft_id: UUID,
        key: str | None,
    ) -> IntentDraft:
        message_id = uuid4()
        try:
            proposed = await self._model.generate(
                purpose="intent_draft",
                caller=Caller("conversation", "conversation", "1"),
                project_id=project_id,
                scope_id=draft_id,
                policy="private",
                owner_text=words,
                validate=lambda value: validate_proposal(value, words),
            )
        except GatewayError as error:
            if key is not None:
                async with self._engine.begin() as conn:
                    repo = ConversationRepository(conn)
                    if error.code == CAPACITY_BUSY:
                        # No provider was called; the same key may try again later.
                        await repo.release_draft_claim(project_id, actor.id, draft_id)
                    else:
                        await repo.record_draft_failure(project_id, actor.id, draft_id, error.code)
            raise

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
