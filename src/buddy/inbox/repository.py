import json
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.inbox.contracts import (
    AttachmentMetadata,
    InboundEnvelope,
    InboxItem,
    InboxStatus,
    ReviewCommand,
    ReviewReceipt,
)
from common.actor import ProjectScope


class InboxDenied(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class Admission:
    result: Literal["created", "duplicate", "conflict", "revision_gap", "scope_changed"]
    inbox_id: UUID | None


class InboxRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def page(
        self, scope: ProjectScope, after: UUID | None, limit: int, *, include_issues: bool = True
    ) -> list[InboxItem]:
        # Newest first. The cursor may itself have expired since the previous page. An
        # unknown or foreign cursor resolves to no row and an empty page.
        rows = await self._connection.execute(
            text("""
            SELECT id, project_id, provider, channel, status, version, source_revision,
                   received_at, retain_until, attachment_count
            FROM inbox.inbound_events
            WHERE project_id = :project_id AND retain_until > now()
                AND (:include_issues OR channel <> 'issue')
                AND (CAST(:after AS uuid) IS NULL OR (received_at, id) < (
                    SELECT c.received_at, c.id FROM inbox.inbound_events c
                    WHERE c.id = :after AND c.project_id = :project_id))
            ORDER BY received_at DESC, id DESC LIMIT :page_size
            """),
            {
                "project_id": scope.project_id,
                "after": after,
                "page_size": limit,
                "include_issues": include_issues,
            },
        )
        return [InboxItem.model_validate(dict(row)) for row in rows.mappings()]

    async def admit(
        self,
        envelope: InboundEnvelope,
        revision: int,
        body: str,
        sender: str | None,
        attachments: list[AttachmentMetadata],
    ) -> Admission:
        key = {
            "provider": envelope.provider_id,
            "channel": envelope.channel,
            "source_account": envelope.source_account_id,
            "event_id": envelope.external_event_id,
            "revision": revision,
        }
        if revision > 1:
            previous = (
                await self._connection.execute(
                    text("""
                SELECT project_id FROM inbox.inbound_events
                WHERE provider = :provider AND channel = :channel AND source_account = :source_account
                    AND external_event_id = :event_id AND source_revision = :revision - 1
                """),
                    key,
                )
            ).scalar_one_or_none()
            if previous is None:
                return Admission("revision_gap", None)
            if previous != envelope.project_id:
                return Admission("scope_changed", None)
        inbox_id = uuid4()
        inserted = (
            await self._connection.execute(
                text("""
            INSERT INTO inbox.inbound_events (
                id, provider, channel, source_account, external_event_id, source_revision,
                project_id, source_digest, source_ref, received_at, attachment_count
            ) VALUES (
                :id, :provider, :channel, :source_account, :event_id, :revision,
                :project_id, :digest, :source_ref, :received_at, :attachment_count
            )
            ON CONFLICT (provider, channel, source_account, external_event_id, source_revision)
            DO NOTHING RETURNING id
            """),
                {
                    **key,
                    "id": inbox_id,
                    "project_id": envelope.project_id,
                    "digest": envelope.body_digest,
                    "source_ref": envelope.body_ref,
                    "received_at": envelope.received_at,
                    "attachment_count": len(attachments),
                },
            )
        ).scalar_one_or_none()
        if inserted is not None:
            await self._connection.execute(
                text("""
                INSERT INTO inbox.inbound_content (source_ref, content, sender_display, attachments)
                VALUES (:source_ref, :content, :sender, CAST(:attachments AS jsonb))
                """),
                {
                    "source_ref": envelope.body_ref,
                    "content": body,
                    "sender": sender,
                    "attachments": json.dumps(
                        [
                            {"ref": str(ref), **metadata.model_dump()}
                            for ref, metadata in zip(
                                envelope.attachment_metadata_refs, attachments, strict=True
                            )
                        ]
                    ),
                },
            )
            return Admission("created", inbox_id)

        existing = (
            await self._connection.execute(
                text("""
            SELECT id, project_id, source_digest FROM inbox.inbound_events
            WHERE provider = :provider AND channel = :channel AND source_account = :source_account
                AND external_event_id = :event_id AND source_revision = :revision
            """),
                key,
            )
        ).one()
        existing_id = UUID(str(existing.id))
        if existing.project_id != envelope.project_id:
            return Admission("scope_changed", None)
        if existing.source_digest != envelope.body_digest:
            await self._connection.execute(
                text("""
                INSERT INTO inbox.quarantined_receipts (inbox_id, observed_digest)
                VALUES (:id, :digest) ON CONFLICT DO NOTHING
                """),
                {"id": existing_id, "digest": envelope.body_digest},
            )
            return Admission("conflict", existing_id)
        return Admission("duplicate", existing_id)

    async def review(
        self, scope: ProjectScope, inbox_id: UUID, command: ReviewCommand
    ) -> tuple[ReviewReceipt, bool]:
        args = {"id": inbox_id, "project": scope.project_id}
        current = (
            await self._connection.execute(
                text("""
            SELECT status, version FROM inbox.inbound_events WHERE id = :id AND project_id = :project
                AND retain_until > now() FOR UPDATE
            """),
                args,
            )
        ).one_or_none()
        if current is None:
            raise InboxDenied(404, "NOT_FOUND")
        if command.decision == "accept":
            raise InboxDenied(409, "CAPABILITY_DISABLED")
        decision = command.decision
        previous = (
            await self._connection.execute(
                text("""
            SELECT actor_id, input_version, result_status FROM inbox.reviews
            WHERE inbox_id = :id AND project_id = :project AND decision = :decision
            """),
                {**args, "decision": decision},
            )
        ).one_or_none()
        if (
            previous is not None
            and previous.actor_id == scope.actor.id
            and previous.input_version == command.expected_version
        ):
            # An exact replay succeeds and reports the item's current state, so a
            # client never continues from a version that later changes replaced.
            return ReviewReceipt(
                inbox_id=inbox_id,
                decision=decision,
                status=cast(InboxStatus, current.status),
                version=current.version,
            ), False
        if (
            current.status == "DISMISSED"
            or previous is not None
            or current.version != command.expected_version
        ):
            raise InboxDenied(409, "REVIEW_CONFLICT")
        status: InboxStatus = (
            "DISMISSED" if decision == "dismiss" else cast(InboxStatus, current.status)
        )
        await self._connection.execute(
            text("""
            INSERT INTO inbox.reviews (inbox_id, project_id, actor_id, decision, input_version, result_status)
            VALUES (:id, :project, :actor, :decision, :version, :status)
            """),
            {
                **args,
                "actor": scope.actor.id,
                "decision": decision,
                "version": current.version,
                "status": status,
            },
        )
        await self._connection.execute(
            text("""
            UPDATE inbox.inbound_events SET status = :status, version = version + 1
            WHERE id = :id AND project_id = :project
            """),
            {**args, "status": status},
        )
        return ReviewReceipt(
            inbox_id=inbox_id, decision=decision, status=status, version=current.version + 1
        ), True
