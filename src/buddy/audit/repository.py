from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

type AuditEvent = Literal[
    "identity_denied",
    "inbound_received",
    "inbound_rejected",
    "inbound_conflict",
    "inbox_reviewed",
    "inbox_dismissed",
    "review_denied",
    "suggestion_created",
    "suggestion_accepted",
    "suggestion_dismissed",
    "conversation_created",
    "intent_draft_created",
    "intent_draft_edited",
    "goal_committed",
    "goal_plan_validated",
    "goal_cancel_requested",
    "goal_state_changed",
    "goal_replanned_fixture",
    "goal_finalization_unconfirmed",
    "goal_limit_reached",
    "task_state_changed",
    "question_created",
    "question_answered",
    "question_declined",
    "question_expired",
    "question_cancelled",
    "action_proposed",
    "action_approved",
    "action_declined",
    "action_revoked",
    "action_expired",
    "action_invalidated",
    "policy_decision",
    "action_reserved",
    "action_executing",
    "action_succeeded",
    "action_failed",
    "action_unknown",
    "action_reconciled",
    "action_review",
    "source_write_denied",
    "memory_created",
    "memory_updated",
    "memory_deleted",
    "memory_expired",
    "artifact_staged",
    "artifact_ready",
    "artifact_linked",
    "artifact_read",
    "artifact_held",
    "artifact_deleting",
    "artifact_deleted",
    "verified_outcome",
    "github_receipt",
    "target_release_authorized",
    "target_released",
]


async def append_audit(
    connection: AsyncConnection,
    trace_id: UUID,
    event: AuditEvent,
    result: Literal["allowed", "denied", "quarantined"],
    *,
    actor_id: UUID | None = None,
    project_id: UUID | None = None,
    target_id: UUID | None = None,
) -> None:
    await connection.execute(
        text("""
        INSERT INTO audit.audit_events (trace_id, event, result, actor_id, project_id, target_id)
        VALUES (:trace_id, :event, :result, :actor_id, :project_id, :target_id)
        """),
        {
            "trace_id": trace_id,
            "event": event,
            "result": result,
            "actor_id": actor_id,
            "project_id": project_id,
            "target_id": target_id,
        },
    )
