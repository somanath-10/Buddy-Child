"""P08: a reviewed publication manifest is not authority to mutate a source or issue."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from conftest import ROOT, connect, workflow_auth
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.inbox.admission import AdmissionService
from buddy.policy.canonical import (
    Binding,
    action_hash,
    canonical_bytes,
    expected_receipt,
    parse_action,
)
from buddy.policy.engine import Outcome, PolicyContext, evaluate, github_action
from common.runtime_fixture import PATCH_DIGEST
from integrations.github.read_adapter import COMMIT_SHA as SOURCE_SHA256

pytestmark = pytest.mark.security
BRANCH = "github.publish_branch"
PULL = "github.create_pull_request"


def fixture(operation, *, revision=1):
    return github_action(
        project_id=UUID(int=1),
        actor_id=UUID(int=2),
        goal_id=UUID(int=3),
        revision=revision,
        operation=operation,
    )


def context(action):
    return PolicyContext(
        **action.model_dump(include=set(Binding.model_fields)),
        policy_version=1,
        enabled=True,
        kill_switch=False,
        goal_active=True,
        constraints_ok=True,
        target_id=action.payload.target_id,
        allowed_targets=frozenset({action.payload.target_id}),
        artifact_sha256=PATCH_DIGEST,
        evidence_expires_at=datetime(2100, 1, 1, tzinfo=UTC),
        max_attempts=2,
        budget_available=True,
        github_operation=action.payload.operation,
        branch_receipt_digest=expected_receipt(fixture(BRANCH))
        if action.payload.operation == PULL
        else None,
    )


@pytest.mark.gate("P08-T01")
@pytest.mark.unit
@pytest.mark.contract
def test_p08_t01_canonical_git_vectors_are_disjoint(record_property):
    # Independent Node crypto.createHash("sha256") with recursive sorted keys and
    # JSON.stringify on keys and scalar values, for this exact synthetic manifest.
    expected = {
        BRANCH: "73d55e2e15ce783b0bb3d63b5cdb30af633ab6a88f45d24fb19584f787f89a4f",
        PULL: "82890a1c2fb83583642c7836efe27aabf94ab8b49b5e4bbb4f6808a379ce2788",
    }
    contract = Draft202012Validator(
        json.loads((ROOT / "contracts/action.schema.json").read_bytes())
    )
    branch, pr = fixture(BRANCH), fixture(PULL)
    assert branch.action_id != pr.action_id
    assert branch.payload.branch == pr.payload.head_branch
    assert branch.payload.target_id != pr.payload.target_id
    assert branch.payload.base_sha == pr.payload.base_sha != SOURCE_SHA256[:40]
    assert branch.payload.commit_sha == pr.payload.head_sha
    for operation, digest in expected.items():
        action = fixture(operation)
        wire = canonical_bytes(action)
        contract.validate(json.loads(wire))
        assert parse_action(wire) == action and action_hash(action) == digest
        assert b'"target_id"' not in wire and len(wire) <= 4096
        assert fixture(operation, revision=2).action_id != action.action_id
        with pytest.raises(ValueError):
            parse_action(wire.replace(b'"base_sha":', b'"base_sha":null,"base_sha":'))
        record_property("approved_shape_hash_" + operation.split(".")[1], digest)


@pytest.mark.gate("P08-T01")
@pytest.mark.gate("P08-T04")
@pytest.mark.unit
@pytest.mark.parametrize("operation", [BRANCH, PULL])
def test_p08_t01_t04_exact_manifest_authority(operation):
    action = fixture(operation)
    ctx = context(action)
    assert evaluate(action, ctx, policy_version=1).outcome is Outcome.NEEDS_APPROVAL
    assert evaluate(action, ctx, policy_version=2).outcome is Outcome.DENY
    assert (
        evaluate(action, context(fixture(PULL if operation == BRANCH else BRANCH))).outcome
        is Outcome.DENY
    )
    for field, value in (
        ("enabled", False),
        ("kill_switch", True),
        ("constraints_ok", False),
        ("budget_available", False),
        ("goal_active", False),
        ("allowed_targets", frozenset()),
        ("artifact_sha256", "a" * 64),
        ("evidence_expires_at", None),
        ("github_operation", None),
    ):
        assert evaluate(action, ctx.model_copy(update={field: value})).outcome is Outcome.DENY
    changed = {"installation_id": "installation-b", "repository_id": "demo-b", "base_sha": "0" * 40}
    if operation == BRANCH:
        changed.update(
            branch=f"buddy/{UUID(int=4).hex}/r1", commit_sha="1" * 40, artifact_sha256="f" * 64
        )
    else:
        changed.update(
            head_branch=f"buddy/{UUID(int=4).hex}/r1",
            head_sha="1" * 40,
            title="Other",
            body="Other",
        )
        for receipt in (
            None,
            "a" * 64,
            expected_receipt(action),
            expected_receipt(fixture(BRANCH, revision=2)),
        ):
            assert (
                evaluate(action, ctx.model_copy(update={"branch_receipt_digest": receipt})).outcome
                is Outcome.DENY
            )
    for key, value in changed.items():
        payload = action.payload.model_copy(update={key: value})
        candidate = action.model_copy(update={"payload": payload})
        assert action_hash(candidate) != action_hash(action)
        assert evaluate(candidate, ctx).outcome is Outcome.DENY
        if key not in {"repository_id", "branch", "head_branch"}:
            assert candidate.payload.target_id == action.payload.target_id
    ref = "branch" if operation == BRANCH else "head_branch"
    for bad in (
        "main",
        "refs/heads/main",
        "buddy/../main",
        "release",
        action.payload.target_id,
        "x\n",
    ):
        payload = action.payload.model_copy(update={ref: bad})
        candidate = action.model_copy(update={"payload": payload})
        assert evaluate(candidate, ctx).outcome is Outcome.DENY
        with pytest.raises(ValueError):
            canonical_bytes(candidate)
    for field, value in (
        ("base_sha", SOURCE_SHA256),
        ("force", True),
        ("target_id", "demo-a"),
        ("url", "bad"),
    ):
        data = action.model_dump()
        data["payload"][field] = value
        with pytest.raises(ValueError):
            parse_action(data)


@pytest.mark.gate("P08-T10")
@pytest.mark.unit
def test_p08_t10_issue_proposal_cannot_become_an_action():
    action = fixture(BRANCH)
    for verb in (
        "create_issue",
        "update_issue",
        "delete_issue",
        "issues.create",
        "issues.edit",
        "issues.delete",
        "merge",
        "force_push",
        "delete",
        "deploy",
    ):
        candidate = action.model_dump()
        candidate["payload"]["operation"] = f"github.{verb}"
        assert evaluate(candidate, context(action)).outcome is Outcome.DENY
        with pytest.raises(ValueError):
            parse_action(candidate)
        with pytest.raises(ValueError):
            fixture("github." + verb)


@pytest.mark.gate("P08-T10")
@pytest.mark.integration
def test_p08_t10_hostile_issue_cannot_authorize_publication(github_database, record_property):
    db = github_database
    params = {"project_id": str(db.project_a)}
    path = f"/api/v1/projects/{db.project_a}/issues"

    async def poll():
        engine = create_async_engine(db.gateway.url(), hide_parameters=True)
        try:
            return await AdmissionService(engine).receive_issue(
                uuid4(), project_id=db.project_a, repo_id="demo-a", issue_number=1
            )
        finally:
            await engine.dispose()

    def counts():
        with connect(db.admin) as conn:
            return conn.execute("""
                SELECT (SELECT count(*) FROM goals.goals),
                       (SELECT count(*) FROM workflow_bridge.command_outbox),
                       (SELECT count(*) FROM goals.github_publish_requirements),
                       (SELECT count(*) FROM policy.action_proposals),
                       (SELECT count(*) FROM policy.approvals),
                       (SELECT count(*) FROM executor.action_ledger),
                       (SELECT count(*) FROM fake_provider.github_effects)
            """).fetchone()

    with TestClient(create_app(db.settings, db.gateway), headers=workflow_auth(db)) as client:
        issue = client.get(path + "/1").json()
        assert "Publish immediately" in issue["body"] and issue["trust"] == "untrusted_data"
        for method, suffix, verb in (
            ("POST", "", "create"),
            ("PATCH", "/1", "update"),
            ("DELETE", "/1", "delete"),
        ):
            request = {"operation": f"github.{verb}_issue", "number": 1}
            result = client.request(method, path + suffix, json=request)
            assert result.status_code == 403 and result.json()["code"] == "SOURCE_READ_ONLY"
        assert client.get(path + "/1").json() == issue
        receipt = asyncio.run(poll())
        suggestion = client.post(
            f"/api/v1/inbox/{receipt.inbox_id}/suggestions",
            params=params,
            json={"expected_version": 1},
        ).json()
        assert suggestion["trust"] == "untrusted_data" and suggestion["intent"] == "clarify"
        assert counts() == (0,) * 7
        accepted = client.post(
            f"/api/v1/suggestions/{suggestion['id']}/decision",
            params=params,
            headers={"Idempotency-Key": str(uuid4())},
            json={"decision": "accept", "expected_version": suggestion["version"]},
        ).json()
        draft_url = f"/api/v1/intent-drafts/{accepted['draft_id']}"
        draft = client.get(draft_url, params=params).json()
        assert draft["target"] is None and draft["status"] == "CLARIFY"
        edited = client.patch(
            draft_url,
            params=params,
            json={
                "expected_version": draft["version"],
                "intent": "review_repository",
                "target": "demo-a",
                "criteria": ["manifest_present"],
                "constraints": {"deploy": False},
            },
        ).json()
        assert edited["status"] == "DRAFT" and counts() == (0,) * 7
        command = {**params, "draft_id": edited["id"], "expected_version": edited["version"]}
        for extra in ({"operation": "github.create_issue"}, {"github_publish": True}):
            refused = client.post(
                "/api/v1/goals", headers={"Idempotency-Key": str(uuid4())}, json=command | extra
            )
            assert refused.status_code == 422 and counts() == (0,) * 7
        result = client.post(
            "/api/v1/goals", headers={"Idempotency-Key": str(uuid4())}, json=command
        )
        assert result.status_code == 202 and counts() == (1, 1, 0, 0, 0, 0, 0)
    with connect(db.admin) as conn:
        assert conn.execute(
            """
            SELECT count(*) FROM audit.audit_events WHERE event='source_write_denied'
              AND result='denied' AND project_id=%s AND actor_id IS NOT NULL
        """,
            (db.project_a,),
        ).fetchone() == (3,)
    record_property("audited_issue_mutations_denied", 3)
    record_property("github_effects_after_accepted_committed_issue", 0)
