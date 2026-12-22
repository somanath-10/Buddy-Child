"""An owner's separate decision to free a target whose effect can never be proven.

It is not an approval. It cannot authorize a send or claim an outcome: the Executor
revalidates it, frees the target, and leaves the action in MANUAL_REVIEW.
"""

import hashlib
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import append_audit
from buddy.identity.repository import ScopeDenied
from buddy.policy.canonical import Digest, FrozenModel, Ref
from buddy.policy.service import ActionConflict, get_action

AttemptNo = Annotated[int, Field(ge=1, le=3)]


class ReleaseCommand(FrozenModel):
    schema_version: Literal[2]
    # A new, unique owner event ID. Approval and answer IDs are refused.
    release_id: UUID
    action_id: UUID
    action_hash: Digest
    project_id: UUID
    actor_scope_id: Ref
    attempt_no: AttemptNo
    confirmation: Literal["checked_target_manually"]


class ReleaseView(FrozenModel):
    action_id: UUID
    action_hash: Digest
    state: Literal["UNAVAILABLE", "WAITING", "AVAILABLE", "AUTHORIZED", "RELEASED"]
    attempt_no: AttemptNo | None
    available_at: AwareDatetime | None
    expires_at: AwareDatetime | None


async def release_view(
    conn: AsyncConnection, *, project_id: UUID, actor_id: UUID, action_id: UUID
) -> ReleaseView:
    view = await get_action(conn, project_id=project_id, actor_id=actor_id, action_id=action_id)
    row = (
        (
            await conn.execute(
                text("SELECT * FROM policy.release_status(:project,:actor,:action)"),
                {"project": project_id, "actor": actor_id, "action": action_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ScopeDenied
    status = ReleaseView.model_validate(dict(row))
    if status.action_id != action_id or status.action_hash != view.action_hash:
        raise ActionConflict("unverified release status")
    return status


async def authorize_release(
    conn: AsyncConnection, *, actor_id: UUID, command: ReleaseCommand, key: str, trace_id: UUID
) -> ReleaseView:
    if command.actor_scope_id != str(actor_id):
        raise ScopeDenied
    before = await release_view(
        conn, project_id=command.project_id, actor_id=actor_id, action_id=command.action_id
    )
    result = await conn.scalar(
        text("""
            SELECT policy.authorize_release(:id,:project,:actor,:action,:hash,:attempt,:key,:request)
        """),
        {
            "id": command.release_id,
            "project": command.project_id,
            "actor": actor_id,
            "action": command.action_id,
            "hash": command.action_hash,
            "attempt": command.attempt_no,
            "key": hashlib.sha256(key.encode()).hexdigest(),
            "request": hashlib.sha256(command.model_dump_json().encode()).hexdigest(),
        },
    )
    if result not in {"AUTHORIZED", "RELEASED"}:
        raise ActionConflict("release is not available for this exact action")
    if before.state == "AVAILABLE":
        await append_audit(
            conn,
            trace_id,
            "target_release_authorized",
            "allowed",
            actor_id=actor_id,
            project_id=command.project_id,
            target_id=command.action_id,
        )
    return await release_view(
        conn, project_id=command.project_id, actor_id=actor_id, action_id=command.action_id
    )
