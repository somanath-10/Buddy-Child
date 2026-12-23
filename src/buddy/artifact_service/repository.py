"""Short database-only artifact transactions. No provider calls in this module."""

from dataclasses import asdict, dataclass
from datetime import datetime
from re import fullmatch
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.artifact_service.contracts import (
    ArtifactChain,
    ArtifactDenied,
    ArtifactLink,
    ArtifactView,
    CatalogSource,
    MediaType,
)
from buddy.audit.repository import AuditEvent, append_audit
from buddy.goals.fixture_policy import FIXTURE_CRITERIA
from buddy.identity.repository import IdentityRepository, ScopeDenied
from buddy.plans.validation import PlanContext, TaskProposal, select_strategy
from buddy.verification.fixture import fake_output, fixture_preimage
from common.actor import ProjectPermission, ProjectScope
from common.strict_json import decode_json
from integrations.object_store import EncryptionEvidence


def binding(scope: ProjectScope, artifact_id: UUID | None = None) -> dict[str, UUID | None]:
    return {"actor": scope.actor.id, "project": scope.project_id, "id": artifact_id}


async def authorize(conn: AsyncConnection, scope: ProjectScope) -> None:
    try:
        await IdentityRepository(conn).require_project(
            scope.actor, scope.project_id, ProjectPermission.REVIEW
        )
    except ScopeDenied:
        raise ArtifactDenied() from None


async def require_provenance(conn: AsyncConnection, scope: ProjectScope, content: bytes) -> None:
    """JSON is not a generic upload format. Rebuild the exact trusted bytes from SQL."""
    try:
        doc = decode_json(content)
        if not isinstance(doc, dict) or not isinstance(doc.get("scope"), str):
            raise ArtifactDenied()
        if not isinstance(doc.get("task"), dict) or not isinstance(doc["task"].get("task_id"), str):
            raise ArtifactDenied()
        if not fullmatch(r"[0-9a-f]{64}", doc["scope"]) or not fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", doc["task"]["task_id"]
        ):
            raise ArtifactDenied()
        row = (
            await conn.execute(
                text("""
            SELECT g.id,g.draft_digest,g.criteria,p.revision,task.value AS proposal,
                   (SELECT jsonb_object_agg(d.depends_on_task_id,r.evidence_digest)
                      FROM tasks.task_dependencies d JOIN tasks.task_results r
                        ON (d.goal_id,d.project_id,d.revision,d.depends_on_task_id)
                         = (r.goal_id,r.project_id,r.revision,r.task_id)
                     WHERE d.goal_id=g.id AND d.revision=p.revision AND d.task_id=:task
                       AND r.verified AND r.valid_until>statement_timestamp()) AS deps
              FROM goals.goals g JOIN plans.plan_revisions p ON g.id=p.goal_id
              CROSS JOIN LATERAL jsonb_array_elements(p.payload->'tasks') task
             WHERE g.project_id=:project AND g.actor_id=:actor AND g.status='RUNNING'
               AND p.status='ACTIVE' AND p.scope_digest=:scope AND task.value->>'task_id'=:task
             LIMIT 2
        """),
                {**binding(scope), "scope": doc["scope"], "task": doc["task"]["task_id"]},
            )
        ).all()
        if len(row) != 1:
            raise ArtifactDenied()
        g = row[0]
        criteria = tuple(dict.fromkeys(p for c in g.criteria for p in FIXTURE_CRITERIA[c]))
        context = PlanContext(g.id, g.revision, f"fixture:{scope.project_id}", criteria)
        task = TaskProposal.model_validate(g.proposal)
        expected = fixture_preimage(
            fake_output(),
            task,
            select_strategy(task, context),
            context,
            g.draft_digest,
            g.deps or {},
        )
        if expected != content:
            raise ArtifactDenied()
    except (ValueError, RecursionError, KeyError):
        raise ArtifactDenied() from None


async def audit(
    conn: AsyncConnection,
    scope: ProjectScope,
    artifact_id: UUID | None,
    event: AuditEvent,
    *,
    trace: UUID | None = None,
    denied: bool = False,
    withheld: bool = False,
) -> None:
    # withheld: an authorized read whose bytes could not be verified or fetched
    # (integrity or storage failure). It is not an access decision, so it is not
    # recorded as a denial.
    await append_audit(
        conn,
        trace or uuid4(),
        event,
        "denied" if denied else "quarantined" if withheld else "allowed",
        actor_id=scope.actor.id,
        project_id=scope.project_id if not denied else None,
        target_id=artifact_id,
    )


@dataclass(frozen=True, slots=True)
class Stored:
    object_ref: str
    mode: Literal["managed_key", "fixture_simulated"]
    key_ref: str
    sha256: str
    media_type: MediaType
    byte_size: int
    retain_until: datetime

    @property
    def evidence(self) -> EncryptionEvidence:
        return EncryptionEvidence(mode=self.mode, key_ref=self.key_ref, sha256=self.sha256)


async def ready(conn: AsyncConnection, scope: ProjectScope, artifact_id: UUID) -> Stored:
    """A ready artifact is readable inside its retention window, and after it for as
    long as a hold or an evidence link keeps it (E-M7). Unkept artifacts still expire."""
    await authorize(conn, scope)
    row = (
        (
            await conn.execute(
                text("""
        SELECT object_ref,mode,key_ref,sha256,media_type,byte_size,retain_until,
               retain_until > clock_timestamp()
                 OR EXISTS (SELECT FROM artifacts.links k WHERE k.artifact_id=a.id) AS kept
          FROM artifacts.artifacts a
         WHERE id=:id AND actor_id=:actor AND project_id=:project AND state='ready'
           AND (EXISTS (SELECT FROM artifacts.links l
                         WHERE l.artifact_id=a.id AND l.link_type='OUTCOME')
             OR EXISTS (SELECT FROM artifacts.catalog_entries c WHERE c.artifact_id=a.id))
    """),
                binding(scope, artifact_id),
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ArtifactDenied()
    stored = dict(row)
    # Past its deadline and unlinked: readable only while held. The gateway cannot
    # read holds, so ask the 0034 owner function. Only this path needs migration 0034.
    if not stored.pop("kept") and not await conn.scalar(
        text("SELECT artifacts.retained_evidence(:id,:actor,:project)"),
        binding(scope, artifact_id),
    ):
        raise ArtifactDenied()
    return Stored(**stored)


async def describe(
    conn: AsyncConnection,
    scope: ProjectScope,
    artifact_id: UUID,
    stored: Stored,
) -> ArtifactView:
    params = binding(scope, artifact_id)
    rows = (
        (
            await conn.execute(
                text("""
        SELECT revision,lower(link_type) AS link_type, role,
          CASE link_type WHEN 'GOAL' THEN goal_id::text WHEN 'TASK' THEN task_id
            WHEN 'ATTEMPT' THEN attempt_id::text WHEN 'OUTCOME' THEN outcome_id::text
            WHEN 'ACTION' THEN action_id::text END AS subject_id
          FROM artifacts.links
         WHERE artifact_id=:id AND actor_id=:actor AND project_id=:project AND sha256=:sha
         ORDER BY link_type LIMIT 6
    """),
                {**params, "sha": stored.sha256},
            )
        )
        .mappings()
        .all()
    )
    catalog = (
        (
            await conn.execute(
                text("""
        SELECT kind,catalog_id,namespace,name,version FROM artifacts.catalog_entries
         WHERE artifact_id=:id AND actor_id=:actor AND project_id=:project AND sha256=:sha
    """),
                {**params, "sha": stored.sha256},
            )
        )
        .mappings()
        .one_or_none()
    )
    if (catalog is not None and rows) or (catalog is None and len(rows) not in (4, 5)):
        raise ArtifactDenied()
    links = [
        ArtifactLink(
            artifact_id=artifact_id,
            project_id=scope.project_id,
            sha256=stored.sha256,
            link_type=row["link_type"],
            subject_id=row["subject_id"],
            role=row["role"],
        )
        for row in rows
    ]
    return ArtifactView(
        artifact_id=artifact_id,
        project_id=scope.project_id,
        sha256=stored.sha256,
        size_bytes=stored.byte_size,
        content_type=stored.media_type,
        encryption_mode=stored.mode,
        retained_until=stored.retain_until,
        links=links,
        revision=rows[0]["revision"] if rows else None,
        catalog=CatalogSource.model_validate(dict(catalog)) if catalog is not None else None,
    )


async def verified_id(
    conn: AsyncConnection,
    scope: ProjectScope,
    chain: ArtifactChain,
    digest: str,
) -> UUID:
    await authorize(conn, scope)
    # No retention deadline here: an artifact with an OUTCOME link is kept, so it stays
    # readable while the link lasts (E-M7). The result itself must still be current.
    row = (
        (
            await conn.execute(
                text("""
        SELECT a.id FROM artifacts.links l JOIN artifacts.artifacts a ON a.id=l.artifact_id
          JOIN tasks.task_results r ON r.id=l.outcome_id AND r.attempt_id=l.attempt_id
         WHERE r.verified AND r.valid_until>clock_timestamp()
           AND l.actor_id=:actor AND l.project_id=:project AND l.sha256=:sha
           AND l.goal_id=:goal_id AND l.revision=:revision AND l.task_id=:task_id
           AND l.attempt_id=:attempt_id AND l.outcome_id=:outcome_id
           AND l.link_type='OUTCOME' AND a.state='ready'
         LIMIT 2
    """),
                {**binding(scope), **asdict(chain), "sha": digest},
            )
        )
        .scalars()
        .all()
    )
    if len(row) != 1:
        raise ArtifactDenied()
    return UUID(str(row[0]))


async def link(
    conn: AsyncConnection,
    scope: ProjectScope,
    artifact_id: UUID,
    chain: ArtifactChain,
    digest: str,
    media_type: MediaType,
    *,
    action_only: bool = False,
) -> None:
    # The database rechecks exact verified result, current fence, persisted patch
    # digest or canonical action payload, scope and role on EVERY insert (incl. retries).
    if action_only and chain.action_id is None:
        raise ArtifactDenied()
    params = {
        **binding(scope, artifact_id),
        **asdict(chain),
        "sha": digest,
        "role": "diff" if media_type == "text/x-diff" else "evidence",
    }
    if not action_only:
        await conn.execute(
            text("""
            INSERT INTO artifacts.links
                (artifact_id, project_id, actor_id, sha256, goal_id, revision, task_id,
                 attempt_id, outcome_id, link_type, role)
            SELECT :id, :project, :actor, :sha, :goal_id, :revision, :task_id,
                   :attempt_id, :outcome_id, kind, :role
              FROM unnest(ARRAY['GOAL','TASK','ATTEMPT','OUTCOME']) kind
        """),
            params,
        )
    if chain.action_id is not None:
        added = await conn.scalar(
            text("""
            INSERT INTO artifacts.links
                (artifact_id, project_id, actor_id, sha256, goal_id, revision, task_id,
                 attempt_id, outcome_id, action_id, link_type, role)
            VALUES (:id, :project, :actor, :sha, :goal_id, :revision, :task_id,
                    :attempt_id, :outcome_id, :action_id, 'ACTION', :role)
            ON CONFLICT DO NOTHING RETURNING artifact_id
        """),
            params,
        )
        if added is None:
            if not await conn.scalar(
                text("""
                SELECT 1 FROM artifacts.links
                 WHERE link_type='ACTION' AND action_id=:action_id AND artifact_id=:id
                   AND sha256=:sha AND actor_id=:actor AND project_id=:project
                   AND goal_id=:goal_id AND revision=:revision AND task_id=:task_id
                   AND attempt_id=:attempt_id AND outcome_id=:outcome_id AND role=:role
            """),
                params,
            ):
                raise ArtifactDenied()
            return
    await audit(conn, scope, artifact_id, "artifact_linked")
