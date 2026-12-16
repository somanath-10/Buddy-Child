import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from local_coder.api.schemas import (
    ActionAccepted,
    ApprovalView,
    CreateRun,
    Decision,
    ErrorBody,
    Health,
    PatchView,
    RunDetail,
    RunView,
)

bearer = HTTPBearer(auto_error=False, scheme_name="LocalSessionToken")


def authenticate(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if credentials is None or not secrets.compare_digest(credentials.credentials, request.app.state.token):
        raise HTTPException(
            401, "A valid local session token is required", headers={"WWW-Authenticate": "Bearer"}
        )


public = APIRouter(prefix="/api/v1")
router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(authenticate)],
    responses={
        401: {"model": ErrorBody},
        404: {"model": ErrorBody},
        409: {"model": ErrorBody},
        422: {"model": ErrorBody},
    },
)


def find_run(request: Request, run_id: str):
    row = request.app.state.store.get(run_id)
    if row is None:
        raise HTTPException(404, "Run not found")
    return row


@public.get("/health", response_model=Health, tags=["system"], operation_id="getHealth")
def health():
    """Read local server metadata. This does not contact the model."""
    return Health()


@router.get("/runs", response_model=list[RunView], tags=["runs"], operation_id="listRuns")
def list_runs(request: Request):
    return request.app.state.store.list()


@router.post("/runs", response_model=RunView, status_code=202, tags=["runs"], operation_id="createRun")
def create_run(body: CreateRun, request: Request):
    """Queue one task. Source access and every subsequent model/tool action wait for approval."""
    return request.app.state.service.create(body)


@router.get("/runs/{run_id}", response_model=RunDetail, tags=["runs"], operation_id="getRun")
def get_run(run_id: str, request: Request, after: int = Query(default=0, ge=0)):
    """Poll progress and the pending approval. Use the last event sequence as `after`."""
    row = find_run(request, run_id)
    store = request.app.state.store
    return {"run": row, "events": store.events(run_id, after), "approval": store.pending(run_id)}


@router.post(
    "/runs/{run_id}/cancel",
    response_model=ActionAccepted,
    status_code=202,
    tags=["runs"],
    operation_id="cancelRun",
)
def cancel_run(run_id: str, request: Request):
    """Cancel pending approvals and prohibit further actions. An approved command may finish."""
    find_run(request, run_id)
    request.app.state.service.cancel(run_id)
    return {"status": "cancelling"}


@router.get("/runs/{run_id}/patch", response_model=PatchView, tags=["artifacts"], operation_id="getPatch")
def get_patch(run_id: str, request: Request):
    row = find_run(request, run_id)
    path = Path(row["artifact_path"]) if row["artifact_path"] else None
    if not path or not (path / "changes.patch").exists():
        raise HTTPException(409, "Patch is not ready")
    return {
        "patch": (path / "changes.patch").read_text(),
        "files": json.loads((path / "changes.json").read_text()),
    }


@router.get(
    "/runs/{run_id}/request-preview",
    response_model=dict,
    tags=["artifacts"],
    operation_id="getModelRequestPreview",
)
def request_preview(run_id: str, request: Request):
    """Read the exact saved model request before approving it; no inference occurs here."""
    row = find_run(request, run_id)
    path = Path(row["artifact_path"]) / "pending-model-request.json" if row["artifact_path"] else None
    if path is None or not path.exists():
        raise HTTPException(409, "Model request preview is not ready")
    return json.loads(path.read_text())


@router.post(
    "/runs/{run_id}/apply",
    response_model=ActionAccepted,
    status_code=202,
    tags=["artifacts"],
    operation_id="requestApply",
)
def request_apply(run_id: str, request: Request):
    """Request application of a verified patch. A separate one-time approval is still required."""
    find_run(request, run_id)
    request.app.state.service.apply(run_id)
    return {"status": "applying"}


@router.post(
    "/approvals/{approval_id}/decision",
    response_model=ApprovalView,
    tags=["approvals"],
    operation_id="decideApproval",
)
def decide_approval(approval_id: str, body: Decision, request: Request):
    """Decide one exact pending action. Invalid challenges and replayed decisions fail closed."""
    store = request.app.state.store
    if store.approval(approval_id) is None:
        raise HTTPException(404, "Approval not found")
    store.decide(approval_id, body.challenge, body.decision)
    return store.approval(approval_id)
