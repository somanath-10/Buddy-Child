"""Private immutable artifact broker. Storage I/O never holds a domain transaction."""

import asyncio
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.artifact_service import repository as repo
from buddy.artifact_service.contracts import (
    ArtifactChain,
    ArtifactDenied,
    ArtifactUnavailable,
    ArtifactView,
    MediaType,
    OutputType,
    StagedArtifact,
    check_attestation,
    check_content,
    check_output,
)
from buddy.artifact_service.retention import collect
from common.actor import ProjectScope
from common.catalog import CatalogReadRequest
from integrations.catalogs import CatalogBroker
from integrations.object_store import BlobError, BlobStore, EncryptionEvidence


class ArtifactService:
    def __init__(self, engine: AsyncEngine, blob_store: BlobStore | None) -> None:
        self.engine = engine
        self._blobs = blob_store
        self._issuer = object()

    @property
    def _store(self) -> BlobStore:
        if self._blobs is None or self._blobs.mode not in ("managed_key", "fixture_simulated"):
            raise ArtifactUnavailable()
        return self._blobs

    @property
    def backend_mode(self) -> str:
        return self._store.mode

    async def stage(
        self,
        scope: ProjectScope,
        content: bytes,
        *,
        media_type: OutputType,
        expected_sha256: str,
    ) -> StagedArtifact:
        check_content(content, expected_sha256)
        check_output(content, media_type)
        return await self._stage(scope, content, media_type, expected_sha256)

    async def _stage(
        self,
        scope: ProjectScope,
        content: bytes,
        media_type: MediaType,
        digest: str,
    ) -> StagedArtifact:
        # Never share object names between scopes or attempts, even for identical bytes.
        artifact_id = uuid4()
        key = f"{digest}-{artifact_id.hex}"
        async with self.engine.begin() as conn:
            await repo.authorize(conn, scope)
            if media_type == "application/json":
                await repo.require_provenance(conn, scope, content)
            await conn.execute(
                text("""
                INSERT INTO artifacts.artifacts
                    (id, actor_id, project_id, sha256, object_ref, byte_size, media_type, backend_mode, retain_until)
                VALUES (:id,:actor,:project,:sha,:key,:size,:media,:mode,statement_timestamp()+interval '30 days')
            """),
                {
                    **repo.binding(scope, artifact_id),
                    "sha": digest,
                    "key": key,
                    "size": len(content),
                    "media": media_type,
                    "mode": self._store.mode,
                },
            )
            await repo.audit(conn, scope, artifact_id, "artifact_staged")
        # The durable intent, even after a lost PUT response, is invisible to
        # readers and eligible for bounded janitor recovery after the grace period.
        try:
            evidence = await asyncio.to_thread(self._store.put, key, content)
            check_attestation(evidence, self._store.mode, digest)
            if await self._get(key, evidence, len(content)) != content:
                raise ArtifactUnavailable()
        except (BlobError, OSError):
            raise ArtifactUnavailable() from None
        seal = (self._issuer, artifact_id, scope, media_type, len(content), evidence)
        return StagedArtifact(artifact_id, scope, media_type, len(content), evidence, seal)

    async def _ready(self, conn: AsyncConnection, staged: StagedArtifact) -> None:
        if type(staged) is not StagedArtifact or staged._seal != (
            self._issuer,
            staged.artifact_id,
            staged.scope,
            staged.media_type,
            staged.byte_size,
            staged.evidence,
        ):
            raise ArtifactDenied()
        await repo.authorize(conn, staged.scope)
        proof = staged.evidence
        check_attestation(proof, self._store.mode, proof.sha256)
        row = await conn.scalar(
            text("""
            UPDATE artifacts.artifacts SET state='ready',mode=:mode,key_ref=:key_ref
             WHERE id=:id AND project_id=:project AND actor_id=:actor AND sha256=:sha
               AND media_type=:media AND byte_size=:size AND state='staged'
               AND updated_at > statement_timestamp()-interval '15 minutes'
            RETURNING id
        """),
            {
                **repo.binding(staged.scope, staged.artifact_id),
                "sha": proof.sha256,
                "mode": proof.mode,
                "key_ref": proof.key_ref,
                "media": staged.media_type,
                "size": staged.byte_size,
            },
        )
        if row is None:
            raise ArtifactDenied()
        await repo.audit(conn, staged.scope, staged.artifact_id, "artifact_ready")

    async def finalize(
        self,
        connection: AsyncConnection,
        staged: StagedArtifact,
        chain: ArtifactChain,
    ) -> None:
        """Called in the verified Tasks transaction, after inserting its result."""
        try:
            async with connection.begin_nested():
                await self._ready(connection, staged)
                await repo.link(
                    connection,
                    staged.scope,
                    staged.artifact_id,
                    chain,
                    staged.evidence.sha256,
                    staged.media_type,
                )
        except IntegrityError:
            raise ArtifactDenied() from None

    async def link_action(
        self,
        connection: AsyncConnection,
        scope: ProjectScope,
        chain: ArtifactChain,
        expected_sha256: str,
    ) -> None:
        try:
            async with connection.begin_nested():
                artifact_id = await repo.verified_id(connection, scope, chain, expected_sha256)
                await repo.link(
                    connection,
                    scope,
                    artifact_id,
                    chain,
                    expected_sha256,
                    "application/json",
                    action_only=True,
                )
        except IntegrityError:
            raise ArtifactDenied() from None

    async def read_verified(
        self,
        scope: ProjectScope,
        chain: ArtifactChain,
        expected_sha256: str,
    ) -> bytes:
        async with self.engine.connect() as conn:
            artifact_id = await repo.verified_id(conn, scope, chain, expected_sha256)
            if chain.action_id is not None and not await conn.scalar(
                text("""
                SELECT 1 FROM artifacts.links WHERE artifact_id=:id AND link_type='ACTION'
                AND action_id=:action_id AND actor_id=:actor AND project_id=:project AND sha256=:sha
            """),
                {
                    **repo.binding(scope, artifact_id),
                    "action_id": chain.action_id,
                    "sha": expected_sha256,
                },
            ):
                raise ArtifactDenied()
        return await self.download(scope, artifact_id)

    async def register_catalog(self, scope: ProjectScope, request: CatalogReadRequest) -> UUID:
        async with self.engine.connect() as conn:
            await repo.authorize(conn, scope)
        broker = CatalogBroker(str(scope.project_id))
        result = broker.read(request)
        if result.artifact_ref is None:
            raise ArtifactDenied()
        content = broker.verified_bytes(result.artifact_ref)
        check_content(content, result.sha256)
        staged = await self._stage(scope, content, "application/octet-stream", result.sha256)
        async with self.engine.begin() as conn:
            await self._ready(conn, staged)
            await conn.execute(
                text("""
                INSERT INTO artifacts.catalog_entries
                    (artifact_id,project_id,actor_id,sha256,kind,catalog_id,namespace,name,version)
                VALUES (:id,:project,:actor,:sha256,:kind,:catalog_id,:namespace,:name,:version)
            """),
                {**repo.binding(scope, staged.artifact_id), **result.model_dump()},
            )
            await repo.audit(conn, scope, staged.artifact_id, "artifact_linked")
        return staged.artifact_id

    async def read_catalog(
        self,
        scope: ProjectScope,
        artifact_id: UUID,
        request: CatalogReadRequest,
    ) -> bytes:
        async with self.engine.connect() as conn:
            await repo.authorize(conn, scope)
            query = CatalogReadRequest.model_validate(request)
            if query.operation != "get_artifact" or query.project_id != str(scope.project_id):
                raise ArtifactDenied()
            row = await conn.scalar(
                text("""
                SELECT 1 FROM artifacts.catalog_entries c JOIN artifacts.artifacts a ON a.id=c.artifact_id
                WHERE c.artifact_id=:id AND c.project_id=:project AND c.actor_id=:actor
                  AND c.kind=:kind AND c.catalog_id=:catalog_id AND c.namespace=:namespace
                  AND c.name=:name AND c.version=:version AND c.sha256=:expected_sha256
                  AND a.byte_size<=:max_bytes
            """),
                {**repo.binding(scope, artifact_id), **query.model_dump()},
            )
            if not row:
                raise ArtifactDenied()
        return await self.download(scope, artifact_id)

    async def _get(self, key: str, evidence: EncryptionEvidence, size: int) -> bytes:
        try:
            check_attestation(evidence, self._store.mode, evidence.sha256)
            content = await asyncio.to_thread(self._store.get, key, evidence)
            check_content(content, evidence.sha256)
            if len(content) != size:
                raise ArtifactUnavailable()
        except (BlobError, ArtifactDenied, OSError):
            raise ArtifactUnavailable() from None
        return content

    async def _denied(self, scope: ProjectScope, trace: UUID | None) -> None:
        async with self.engine.begin() as conn:
            await repo.audit(conn, scope, None, "artifact_read", trace=trace, denied=True)

    async def _withheld(self, scope: ProjectScope, artifact_id: UUID, trace: UUID | None) -> None:
        async with self.engine.begin() as conn:
            await repo.audit(conn, scope, artifact_id, "artifact_read", trace=trace, withheld=True)

    async def download(
        self,
        scope: ProjectScope,
        artifact_id: UUID,
        *,
        trace: UUID | None = None,
    ) -> bytes:
        try:
            async with self.engine.connect() as conn:
                stored = await repo.ready(conn, scope, artifact_id)
            content = await self._get(stored.object_ref, stored.evidence, stored.byte_size)
            # Revocation or expiry during I/O must also prevent release.
            async with self.engine.begin() as conn:
                if await repo.ready(conn, scope, artifact_id) != stored:
                    raise ArtifactDenied()
                await repo.audit(conn, scope, artifact_id, "artifact_read", trace=trace)
            return content
        except ArtifactUnavailable:
            # Only reached after the scoped ready() check: an outage or integrity
            # failure, not an access denial.
            await self._withheld(scope, artifact_id, trace)
            raise
        except ArtifactDenied:
            await self._denied(scope, trace)
            raise

    async def metadata(
        self,
        scope: ProjectScope,
        artifact_id: UUID,
        *,
        trace: UUID | None = None,
    ) -> ArtifactView:
        try:
            async with self.engine.begin() as conn:
                stored = await repo.ready(conn, scope, artifact_id)
                view = await repo.describe(conn, scope, artifact_id, stored)
                await repo.audit(conn, scope, artifact_id, "artifact_read", trace=trace)
            return view
        except ArtifactDenied:
            await self._denied(scope, trace)
            raise

    async def goal_refs(
        self,
        scope: ProjectScope,
        goal_id: UUID,
        *,
        trace: UUID | None = None,
    ) -> list[UUID]:
        try:
            async with self.engine.begin() as conn:
                await repo.authorize(conn, scope)
                params = {**repo.binding(scope), "goal": goal_id}
                if not await conn.scalar(
                    text("""
                    SELECT 1 FROM goals.goals WHERE id=:goal AND actor_id=:actor AND project_id=:project
                """),
                    params,
                ):
                    raise ArtifactDenied()
                # Linked evidence stays listed while the link lasts (E-M7).
                rows = await conn.scalars(
                    text("""
                    SELECT l.artifact_id FROM artifacts.links l
                    JOIN artifacts.artifacts a ON a.id=l.artifact_id
                    WHERE l.goal_id=:goal AND l.actor_id=:actor AND l.project_id=:project
                      AND l.link_type='GOAL' AND a.state='ready'
                    ORDER BY l.revision,l.task_id,l.artifact_id LIMIT 100
                """),
                    params,
                )
                refs = [UUID(str(row)) for row in rows]
                # artifact_read targets an artifact, never the goal id: record each
                # artifact reference that this bounded listing disclosed.
                for artifact_id in refs:
                    await repo.audit(conn, scope, artifact_id, "artifact_read", trace=trace)
                return refs
        except ArtifactDenied:
            await self._denied(scope, trace)
            raise

    async def hold(
        self,
        scope: ProjectScope,
        artifact_id: UUID,
        reason: Literal["audit", "verification"],
    ) -> None:
        if reason not in ("audit", "verification"):
            raise ArtifactDenied()
        try:
            async with self.engine.begin() as conn:
                await repo.ready(conn, scope, artifact_id)
                await conn.execute(
                    text("""
                    INSERT INTO artifacts.holds (artifact_id,project_id,actor_id,reason)
                    VALUES (:id,:project,:actor,:reason) ON CONFLICT DO NOTHING
                """),
                    {**repo.binding(scope, artifact_id), "reason": reason},
                )
                await repo.audit(conn, scope, artifact_id, "artifact_held")
        except IntegrityError:
            raise ArtifactDenied() from None

    async def cleanup(self, scope: ProjectScope, *, limit: int = 50) -> int:
        return await collect(self.engine, self._store, scope, limit)
