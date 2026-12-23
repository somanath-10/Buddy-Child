"""Authenticated, exact-action review. There is deliberately no execute endpoint."""

import re
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.conversation.routes import BODY_ERRORS, body, json_document, missing
from buddy.conversation.service import require_owner
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from buddy.policy.approvals import (
    ApprovalCommand,
    DecisionReceipt,
    OwnerCommand,
    RevokeCommand,
    RevokeReceipt,
    record_decision,
)
from buddy.policy.releases import ReleaseCommand, ReleaseView, authorize_release, release_view
from buddy.policy.service import (
    ActionConflict,
    ActionPage,
    ActionView,
    ExecutionReceipt,
    get_action,
    owner_actions,
    owner_receipt,
)
from common.actor import Actor


def _document(schema: type[OwnerCommand] | type[ReleaseCommand]) -> dict[str, object]:
    return {
        **json_document(schema),
        "parameters": [
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "maxLength": 100},
            }
        ],
    }


def _conflict() -> RequestRejected:
    return RequestRejected(409, "ACTION_CONFLICT", "Decision conflicts with current action.")


def _idempotency_key(request: Request) -> str:
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", keys[0]):
        raise RequestRejected(422, "IDEMPOTENCY_KEY_REQUIRED", "Provide one valid idempotency key.")
    return keys[0]


def install_actions(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    @router.get("/goals/{goal_id}/actions")
    async def list_actions(
        goal_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> ActionPage:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                if await GoalsRepository(conn).get(project_id, actor.id, goal_id) is None:
                    raise missing()
                return await owner_actions(
                    conn, project_id=project_id, actor_id=actor.id, goal_id=goal_id
                )
        except ScopeDenied as error:
            raise missing() from error

    @router.get("/actions/{action_id}")
    async def preview_action(
        action_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> ActionView:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                return await get_action(
                    conn, project_id=project_id, actor_id=actor.id, action_id=action_id
                )
        except ScopeDenied as error:
            raise missing() from error
        except ActionConflict as error:
            raise _conflict() from error

    @router.get("/actions/{action_id}/receipt")
    async def execution_receipt(
        action_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> ExecutionReceipt:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                return await owner_receipt(
                    conn, project_id=project_id, actor_id=actor.id, action_id=action_id
                )
        except ScopeDenied as error:
            raise missing() from error
        except ActionConflict as error:
            raise _conflict() from error

    async def decide(
        request: Request,
        action_id: UUID,
        project_id: UUID,
        actor: Actor,
        command: OwnerCommand,
    ) -> DecisionReceipt:
        key = _idempotency_key(request)
        if command.project_id != project_id or command.action_id != action_id:
            raise _conflict()
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, project_id)
                receipt = await record_decision(
                    conn,
                    actor_id=actor.id,
                    command=command,
                    key=key,
                    trace_id=UUID(request.state.request_id),
                )
        except ScopeDenied as error:
            raise missing() from error
        except ActionConflict as error:
            raise _conflict() from error
        if receipt is None:
            raise RequestRejected(410, "ACTION_GONE", "Action expired or was invalidated.")
        return receipt

    errors: dict[int | str, dict[str, object]] = {
        **BODY_ERRORS,
        409: {"model": ErrorBody},
        410: {"model": ErrorBody},
    }

    @router.post(
        "/actions/{action_id}/approval",
        status_code=202,
        responses=errors,
        openapi_extra=_document(ApprovalCommand),
    )
    async def approve_action(
        action_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> DecisionReceipt:
        return await decide(
            request, action_id, project_id, actor, await body(request, ApprovalCommand)
        )

    @router.post(
        "/actions/{action_id}/revoke",
        status_code=202,
        responses=errors,
        openapi_extra=_document(RevokeCommand),
    )
    async def revoke_action(
        action_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> RevokeReceipt:
        receipt = await decide(
            request, action_id, project_id, actor, await body(request, RevokeCommand)
        )
        if not isinstance(receipt, RevokeReceipt):
            raise RuntimeError("revoke receipt without its effect state")
        return receipt

    @router.get("/actions/{action_id}/release")
    async def release_state(
        action_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> ReleaseView:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                return await release_view(
                    conn, project_id=project_id, actor_id=actor.id, action_id=action_id
                )
        except ScopeDenied as error:
            raise missing() from error
        except ActionConflict as error:
            raise _conflict() from error

    @router.post(
        "/actions/{action_id}/release",
        status_code=202,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}},
        openapi_extra=_document(ReleaseCommand),
    )
    async def release_target(
        action_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> ReleaseView:
        key = _idempotency_key(request)
        command = await body(request, ReleaseCommand)
        if command.project_id != project_id or command.action_id != action_id:
            raise _conflict()
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, project_id)
                return await authorize_release(
                    conn,
                    actor_id=actor.id,
                    command=command,
                    key=key,
                    trace_id=UUID(request.state.request_id),
                )
        except ScopeDenied as error:
            raise missing() from error
        except ActionConflict as error:
            raise _conflict() from error
