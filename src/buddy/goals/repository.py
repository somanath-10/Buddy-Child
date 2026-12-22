import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.conversation.repository import ConversationRepository
from buddy.conversation.service import fixture_targets
from buddy.goals.fixture_policy import fixture_goal_error
from buddy.goals.schemas import CommitGoal, Goal


class CommitConflict(Exception):
    pass


class DraftNotFound(Exception):
    pass


class AdmissionFull(Exception):
    pass


PROJECT_OUTSTANDING_CAP = 50
# Keep the terminal-state predicate aligned with the partial admission index.
_PROJECT_OUTSTANDING_QUERY = """
SELECT count(*) FROM (
    SELECT id FROM goals.goals
    WHERE project_id=:project AND status NOT IN
        ('COMPLETED','FAILED','PARTIAL','CANCELLED','REQUIRES_REVIEW')
    LIMIT :cap
) admitted
"""


class GoalsRepository:
    def __init__(self, conn: AsyncConnection) -> None:
        self.conn = conn

    async def lock(self, project_id: UUID, actor_id: UUID) -> None:
        # Transaction-scoped serialization per actor/project; unrelated scopes remain independent.
        await self.conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
            {"scope": f"goal:{project_id}:{actor_id}"},
        )

    async def commit(
        self,
        *,
        command: CommitGoal,
        actor_id: UUID,
        key: str,
        digest: str,
        allow_isolated_goals: bool | None = None,
    ) -> tuple[UUID, bool]:
        args = {
            "p": command.project_id,
            "a": actor_id,
            "d": command.draft_id,
            "version": command.expected_version,
            "key": key,
            "digest": digest,
        }
        await self.lock(command.project_id, actor_id)
        previous = (
            (
                await self.conn.execute(
                    text("""
                SELECT goal_id,request_digest FROM goals.commit_keys
                WHERE project_id=:p AND actor_id=:a AND idempotency_key=:key
            """),
                    args,
                )
            )
            .mappings()
            .one_or_none()
        )
        if previous is not None:
            if previous["request_digest"] != digest:
                raise CommitConflict("IDEMPOTENCY_CONFLICT")
            return UUID(str(previous["goal_id"])), False

        draft = (
            (
                await self.conn.execute(
                    text("""
                SELECT id,project_id,actor_id,version,status,intent,target,criteria,constraints,
                       source_suggestion_id,source_ref,owner_message_id FROM conversation.intent_drafts
                WHERE project_id=:p AND actor_id=:a AND id=:d FOR UPDATE
            """),
                    args,
                )
            )
            .mappings()
            .one_or_none()
        )
        if draft is None:
            raise DraftNotFound
        if draft["status"] == "COMMITTED":
            raise CommitConflict("DRAFT_ALREADY_COMMITTED")
        if draft["version"] != command.expected_version:
            raise CommitConflict("VERSION_CONFLICT")
        if draft["status"] != "DRAFT":
            raise CommitConflict("DRAFT_NOT_READY")
        # Historical test surfaces keep their original contract. For the current
        # surface validate the exact locked revision after returning any committed
        # replay, and before creating or freezing anything.
        if allow_isolated_goals is not None:
            error = fixture_goal_error(
                draft["intent"],
                draft["target"],
                draft["criteria"],
                targets=await fixture_targets(self.conn, command.project_id),
                allow_isolated_goals=allow_isolated_goals,
            )
            if error is not None:
                raise CommitConflict(error)

        # This separate project lock covers owners sharing one project. Existing
        # exact request replays return above even when admission is saturated.
        await self.conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
            {"scope": f"goal-admission:{command.project_id}"},
        )
        outstanding = await self.conn.scalar(
            text(_PROJECT_OUTSTANDING_QUERY),
            {"project": command.project_id, "cap": PROJECT_OUTSTANDING_CAP},
        )
        if outstanding >= PROJECT_OUTSTANDING_CAP:
            raise AdmissionFull

        goal_id = uuid4()
        args["g"] = goal_id
        args["draft_digest"] = hashlib.sha256(
            json.dumps(dict(draft), default=str, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        inserted = (
            await self.conn.execute(
                text("""
                INSERT INTO goals.goals
                (id,project_id,actor_id,draft_id,draft_version,draft_digest,source_suggestion_id,source_ref,
                 intent,target,criteria,constraints,status,version)
                SELECT :g,project_id,actor_id,id,version,:draft_digest,source_suggestion_id,source_ref,
                 intent,target,criteria,constraints,'COMMITTED',1
                FROM conversation.intent_drafts WHERE project_id=:p AND actor_id=:a AND id=:d
                  AND version=:version AND status='DRAFT'
                ON CONFLICT (draft_id) DO NOTHING RETURNING id
            """),
                args,
            )
        ).scalar_one_or_none()
        if inserted is None:
            raise CommitConflict("DRAFT_ALREADY_COMMITTED")
        if not await ConversationRepository(self.conn).freeze_draft(
            command.project_id, actor_id, command.draft_id, command.expected_version
        ):
            raise CommitConflict("VERSION_CONFLICT")
        await self.conn.execute(
            text("""
            INSERT INTO goals.commit_keys (project_id,actor_id,idempotency_key,request_digest,goal_id)
            VALUES (:p,:a,:key,:digest,:g)
        """),
            args,
        )
        return goal_id, True

    async def get(self, project_id: UUID, actor_id: UUID, goal_id: UUID) -> Goal | None:
        row = (
            (
                await self.conn.execute(
                    text("""
            SELECT id, project_id, actor_id, draft_id, draft_version, draft_digest,
                   source_suggestion_id, source_ref, intent, target, criteria, constraints,
                   status, version, created_at
            FROM goals.goals WHERE project_id=:p AND actor_id=:a AND id=:g
        """),
                    {"p": project_id, "a": actor_id, "g": goal_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return Goal.model_validate(dict(row)) if row is not None else None

    async def list(
        self, project_id: UUID, actor_id: UUID, limit: int, cursor: UUID | None
    ) -> list[Goal]:
        # Newest first. An unknown or foreign cursor resolves to no row and an empty page.
        rows = await self.conn.execute(
            text("""
            SELECT id, project_id, actor_id, draft_id, draft_version, draft_digest,
                   source_suggestion_id, source_ref, intent, target, criteria, constraints,
                   status, version, created_at
            FROM goals.goals WHERE project_id=:p AND actor_id=:a
              AND (CAST(:cursor AS uuid) IS NULL OR (created_at,id) < (
                  SELECT c.created_at,c.id FROM goals.goals c
                  WHERE c.id=:cursor AND c.project_id=:p AND c.actor_id=:a))
            ORDER BY created_at DESC, id DESC LIMIT :limit
        """),
            {"p": project_id, "a": actor_id, "limit": limit, "cursor": cursor},
        )
        return [Goal.model_validate(dict(row)) for row in rows.mappings()]
