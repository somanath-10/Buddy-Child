from collections import defaultdict
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import AuditEvent, append_audit
from buddy.identity.repository import IdentityRepository
from buddy.memory.schemas import Correction, Evidence, Fact, FactBody, Instruction
from common.actor import Actor, ProjectPermission, ProjectScope

MAX_CURRENT = 256

# Only authorized active memberships enter the bounded candidate set. There is no
# cross-request cache, vector index or remote search provider.
_SCOPED = """
SELECT f.id,f.actor_id,f.project_id,f.version,f.kind,f.topic,f.content,f.source_ref,
       f.trust,f.sensitivity,f.created_at,f.expires_at,f.retain_until,
       CASE WHEN f.superseded_at IS NOT NULL THEN 'superseded'
            WHEN f.expires_at <= statement_timestamp() THEN 'expired' END AS stale_reason
FROM memory.facts f
JOIN identity.memberships m ON (m.actor_id,m.project_id)=(f.actor_id,f.project_id)
JOIN identity.identities i ON i.id=m.actor_id
JOIN identity.projects p ON p.id=m.project_id
WHERE f.actor_id=:actor AND f.project_id=:project AND m.active AND m.role='owner'
  AND i.active AND p.active AND f.deleted_at IS NULL AND f.retain_until>statement_timestamp()
"""


class MemoryConflict(Exception):
    """A stale version, missing explicit confirmation or project limit."""


class FactMissing(Exception):
    """Scoped fact is not available."""


def classify(facts: list[Fact]) -> list[Fact]:
    """Topics identify assertions. Contradictions never promote a source."""
    instructions: dict[str, set[str]] = defaultdict(set)
    evidence: dict[str, set[str]] = defaultdict(set)
    for fact in facts:
        if fact.stale_reason is not None:
            continue
        if fact.kind == "instruction":
            instructions[fact.topic].add(fact.content)
        elif fact.kind == "fact":
            evidence[fact.topic].add(fact.content)

    for fact in facts:
        if fact.stale_reason is not None:
            continue
        confirmed = instructions[fact.topic]
        if fact.kind == "instruction":
            if len(confirmed) > 1:
                fact.stale_reason = "conflict"
        elif confirmed and confirmed != {fact.content}:
            fact.stale_reason = "shadowed"
        elif fact.kind == "fact" and len(evidence[fact.topic]) > 1:
            fact.stale_reason = "conflict"
    return facts


class MemoryRepository:
    def __init__(self, conn: AsyncConnection, scope: ProjectScope) -> None:
        self.conn = conn
        self.scope = scope
        self.ids = {"project": scope.project_id, "actor": scope.actor.id}

    @classmethod
    async def scoped(
        cls, conn: AsyncConnection, actor: Actor, project: UUID, *, lock: bool = False
    ) -> "MemoryRepository":
        identity = IdentityRepository(conn)
        scope = await identity.require_project(actor, project, ProjectPermission.REVIEW)
        if lock:
            # Final plan binding and all mutations share this transaction-scoped lock.
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
                {"scope": f"memory:{project}:{actor.id}"},
            )
            await identity.require_project(actor, project, ProjectPermission.REVIEW)
        return cls(conn, scope)

    async def current(self) -> list[Fact]:
        # Live heads come first and alone count toward the cap. Expired heads are
        # stale data that never compete with an instruction; at most MAX_CURRENT of
        # them are returned while they wait for cleanup at their retention deadline.
        rows = await self.conn.execute(
            text(
                _SCOPED
                + " AND f.superseded_at IS NULL"
                + " ORDER BY f.expires_at<=statement_timestamp(),f.id LIMIT :cap"
            ),
            {**self.ids, "cap": 2 * MAX_CURRENT + 1},
        )
        facts = [Fact.model_validate(dict(row)) for row in rows.mappings()]
        live = [fact for fact in facts if fact.stale_reason is None]
        if len(live) > MAX_CURRENT:
            # Never silently discard a competing approved instruction.
            raise MemoryConflict
        expired = [fact for fact in facts if fact.stale_reason is not None][:MAX_CURRENT]
        return classify(sorted(live + expired, key=lambda fact: fact.id))

    async def page(self, limit: int, cursor: UUID | None) -> list[Fact]:
        """Classify the whole bounded set, then page it newest fact first.

        A fact keeps the place of its first version, so a correction or an erasure between
        two pages can neither repeat nor skip another fact.
        """
        rows = await self.conn.execute(
            text("""
            SELECT id, min(created_at) AS created FROM memory.facts
            WHERE actor_id=:actor AND project_id=:project GROUP BY id
            """),
            self.ids,
        )
        first = {row.id: (row.created, row.id) for row in rows}
        facts = sorted(await self.current(), key=lambda f: first[f.id], reverse=True)
        if cursor is None:
            return facts[:limit]
        if cursor not in first:
            return []
        return [f for f in facts if first[f.id] < first[cursor]][:limit]

    async def get(self, fact_id: UUID, version: int | None = None) -> Fact:
        if version is not None:
            row = (
                (
                    await self.conn.execute(
                        text(
                            _SCOPED
                            + " AND f.id=:id AND f.version=:v AND f.superseded_at IS NOT NULL"
                        ),
                        {**self.ids, "id": fact_id, "v": version},
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is not None:
                return Fact.model_validate(dict(row))
        for fact in await self.current():
            if fact.id == fact_id and version in (None, fact.version):
                return fact
        raise FactMissing

    async def _audit(self, trace: UUID, event: AuditEvent, fact_id: UUID) -> None:
        await append_audit(
            self.conn,
            trace,
            event,
            "allowed",
            actor_id=self.scope.actor.id,
            project_id=self.scope.project_id,
            target_id=fact_id,
        )

    async def _insert(
        self,
        trace: UUID,
        fact_id: UUID,
        version: int,
        kind: str,
        topic: str,
        command: FactBody,
    ) -> Fact:
        await self.conn.execute(
            text("""
            INSERT INTO memory.facts
              (id,actor_id,project_id,version,kind,topic,content,source_ref,trust,sensitivity,
               expires_at,retain_until)
            VALUES (:id,:actor,:project,:version,:kind,:topic,:content,:source,:trust,:sensitivity,
                    statement_timestamp()+make_interval(secs=>:ttl),
                    statement_timestamp()+make_interval(secs=>:retention))
            """),
            {
                **self.ids,
                "id": fact_id,
                "version": version,
                "kind": kind,
                "topic": topic,
                "content": command.content,
                "source": trace,
                "sensitivity": command.sensitivity,
                "trust": "owner_confirmed" if kind == "instruction" else "untrusted",
                "ttl": command.expires_in_seconds,
                "retention": command.retain_for_seconds or command.expires_in_seconds,
            },
        )
        await self._audit(trace, "memory_created" if version == 1 else "memory_updated", fact_id)
        return await self.get(fact_id)

    async def create(self, trace: UUID, command: Evidence | Instruction) -> Fact:
        kind = "instruction" if isinstance(command, Instruction) else command.kind
        return await self._insert(trace, uuid4(), 1, kind, command.topic, command)

    async def correct(self, trace: UUID, fact_id: UUID, command: Correction) -> Fact:
        prior = await self.get(fact_id)
        if (
            prior.version != command.expected_version
            or prior.version >= 1_000_000
            or (prior.kind == "instruction") != command.confirm_instruction
        ):
            raise MemoryConflict
        changed = await self.conn.scalar(
            text("""
            UPDATE memory.facts SET superseded_at=statement_timestamp()
            WHERE actor_id=:actor AND project_id=:project AND id=:id AND version=:version
              AND superseded_at IS NULL AND deleted_at IS NULL RETURNING id
            """),
            {**self.ids, "id": fact_id, "version": prior.version},
        )
        if changed is None:
            raise MemoryConflict
        return await self._insert(
            trace, fact_id, prior.version + 1, prior.kind, prior.topic, command
        )

    async def erase(self, trace: UUID, fact_id: UUID, expected: int) -> int:
        # A shorter retention window on a correction can make the head expire
        # before an older revision. The owner must still be able to erase all
        # retained revisions without reading expired payloads.
        args = {**self.ids, "id": fact_id}
        head = await self.conn.scalar(
            text("""
            SELECT version FROM memory.facts
            WHERE actor_id=:actor AND project_id=:project AND id=:id AND superseded_at IS NULL
            """),
            args,
        )
        if head is None:
            raise FactMissing
        if head != expected:
            raise MemoryConflict
        count = await self.conn.scalar(
            text("""
            WITH erased AS (
                UPDATE memory.facts SET deleted_at=statement_timestamp(),content=NULL
                WHERE actor_id=:actor AND project_id=:project AND id=:id AND deleted_at IS NULL
                RETURNING 1
            )
            SELECT count(*) FROM erased
            """),
            args,
        )
        if not isinstance(count, int) or not count:
            raise FactMissing
        await self._audit(trace, "memory_deleted", fact_id)
        return count

    async def cleanup(self, trace: UUID) -> int:
        erased = await self.conn.execute(
            text("""
            WITH due AS (
                SELECT id,version FROM memory.facts
                WHERE actor_id=:actor AND project_id=:project AND deleted_at IS NULL
                  AND retain_until<=statement_timestamp()
                ORDER BY retain_until,id,version LIMIT 128 FOR UPDATE SKIP LOCKED
            )
            UPDATE memory.facts f SET deleted_at=statement_timestamp(),content=NULL
            FROM due WHERE (f.id,f.version)=(due.id,due.version)
              AND f.actor_id=:actor AND f.project_id=:project RETURNING f.id
            """),
            self.ids,
        )
        versions = erased.scalars().all()
        for fact_id in set(versions):
            await self._audit(trace, "memory_expired", fact_id)
        return len(versions)
