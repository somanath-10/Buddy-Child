from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.audit.repository import append_audit
from buddy.identity.repository import IdentityRepository
from buddy.inbox.contracts import InboundEnvelope, InboundReceipt
from buddy.inbox.repository import InboxRepository
from integrations.github.issue_ingress import IssueIngress
from integrations.github.read_adapter import SourceDenied
from integrations.ingress.ports import IngressAdapter, VerifiedDelivery
from integrations.ingress.signing import IngressRejected


class AdmissionService:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def receive(
        self,
        adapter: IngressAdapter,
        trace_id: UUID,
        *,
        source: str,
        timestamp: str,
        signature: str,
        raw: bytes,
    ) -> InboundReceipt:
        now = datetime.now(UTC)
        try:
            delivery = adapter.accept(
                source=source, timestamp=timestamp, signature=signature, raw=raw, now=now
            )
            if delivery.channel == "issue":
                raise IngressRejected(403, "UNSUPPORTED_CHANNEL")
        except IngressRejected:
            async with self._engine.begin() as connection:
                await append_audit(connection, trace_id, "inbound_rejected", "denied")
            raise

        return await self._admit(delivery, trace_id, now)

    async def receive_issue(
        self, trace_id: UUID, *, project_id: UUID, repo_id: str, issue_number: int
    ) -> InboundReceipt:
        """Worker-only local pull. The project is rechecked in the admission transaction."""
        try:
            async with self._engine.connect() as connection:
                delivery = await IssueIngress.poll(
                    connection, project_id=project_id, repo_id=repo_id, issue_number=issue_number
                )
        except SourceDenied:
            async with self._engine.begin() as connection:
                await append_audit(connection, trace_id, "inbound_rejected", "denied")
            raise IngressRejected(403, "UNMAPPED_SOURCE") from None
        return await self._admit(delivery, trace_id, datetime.now(UTC), project_id)

    async def _admit(
        self,
        delivery: VerifiedDelivery,
        trace_id: UUID,
        now: datetime,
        expected_project: UUID | None = None,
    ) -> InboundReceipt:
        message = delivery.message
        async with self._engine.begin() as connection:
            project_id = await IdentityRepository(connection).mapped_project(delivery.project_key)
            if project_id is None or (
                expected_project is not None and project_id != expected_project
            ):
                await append_audit(connection, trace_id, "inbound_rejected", "denied")
                error = IngressRejected(403, "UNMAPPED_SOURCE")
            else:
                envelope = InboundEnvelope(
                    provider_id=delivery.provider,
                    channel=delivery.channel,
                    source_account_id=message.source_account_id,
                    external_event_id=message.external_event_id,
                    project_id=project_id,
                    received_at=now,
                    body_ref=uuid4(),
                    body_digest=sha256(message.model_dump_json().encode()).hexdigest(),
                    attachment_metadata_refs=tuple(uuid4() for _ in message.attachments),
                )
                admission = await InboxRepository(connection).admit(
                    envelope,
                    message.revision,
                    message.content,
                    message.sender_display,
                    message.attachments,
                )
                if admission.result == "created":
                    await append_audit(
                        connection,
                        trace_id,
                        "inbound_received",
                        "allowed",
                        project_id=project_id,
                        target_id=admission.inbox_id,
                    )
                if admission.result in ("created", "duplicate"):
                    assert admission.inbox_id is not None
                    return InboundReceipt(inbox_id=admission.inbox_id)
                if admission.result == "conflict":
                    await append_audit(
                        connection,
                        trace_id,
                        "inbound_conflict",
                        "quarantined",
                        project_id=project_id,
                        target_id=admission.inbox_id,
                    )
                else:
                    await append_audit(connection, trace_id, "inbound_rejected", "denied")
                error = IngressRejected(
                    409,
                    "REVISION_GAP" if admission.result == "revision_gap" else "DELIVERY_CONFLICT",
                )
        raise error
