"""P07 scoped source reads and the untrusted issue-to-owner handoff."""

import asyncio
from uuid import UUID, uuid4

import pytest
from conftest import connect, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.inbox.admission import AdmissionService
from common.runtime_fixture import INPUT_BYTES, INPUT_DIGEST, README_BYTES
from integrations.github import read_adapter as source
from integrations.github.read_adapter import (
    COMMIT_SHA,
    MAIN,
    MAX_BYTES,
    PAGE_LIMIT,
    GitReadAdapter,
    SourceDenied,
)
from integrations.ingress.signing import IngressRejected

pytestmark = pytest.mark.security


@pytest.fixture
def reader(artifact_database):
    db = artifact_database
    with TestClient(create_app(db.settings, db.gateway), headers=workflow_auth(db)) as client:
        yield client


def counts(db):
    with connect(db.admin) as conn:
        return conn.execute("""
            SELECT (SELECT count(*) FROM inbox.inbound_events),
                   (SELECT count(*) FROM inbox.inbox_suggestions),
                   (SELECT count(*) FROM conversation.intent_drafts),
                   (SELECT count(*) FROM goals.goals),
                   (SELECT count(*) FROM workflow_bridge.command_outbox),
                   (SELECT count(*) FROM tasks.tasks),
                   (SELECT count(*) FROM policy.action_proposals),
                   (SELECT count(*) FROM executor.action_ledger),
                   (SELECT count(*) FROM fake_provider.effects)
        """).fetchone()


async def poll(db, repo="demo-a", number=1, project=None):
    engine = create_async_engine(db.gateway.url(), hide_parameters=True)
    try:
        return await AdmissionService(engine).receive_issue(
            uuid4(), project_id=project or db.project_a, repo_id=repo, issue_number=number
        )
    finally:
        await engine.dispose()


@pytest.mark.gate("P07-T04")
@pytest.mark.unit
def test_p07_t04_closed_fixture_tree_and_pins(monkeypatch, record_property):
    project = uuid4()
    broker = GitReadAdapter(project, "demo-a")
    assert broker.resolve_repository(project, "installation-a", "demo-a") == "demo-a"
    assert broker.resolve_commit(MAIN) == broker.resolve_commit(COMMIT_SHA) == COMMIT_SHA
    assert broker.export(COMMIT_SHA) == {"README.md": README_BYTES, "calc.py": INPUT_BYTES}
    assert broker.read_blob(COMMIT_SHA, "calc.py", len(INPUT_BYTES)) == INPUT_BYTES
    assert broker.list_tree(COMMIT_SHA, page=1, size=1).next_page == 2
    assert broker.list_tree(COMMIT_SHA, page=2, size=1).items[0].sha256 == INPUT_DIGEST
    assert broker.find_exact_branch("demo-a", MAIN, COMMIT_SHA) == COMMIT_SHA
    assert broker.find_exact_pull_request("demo-a", 4, COMMIT_SHA).head_sha == COMMIT_SHA
    with pytest.raises(SourceDenied):
        broker.find_exact_branch("demo-a", MAIN, "b" * 64)
    with pytest.raises(SourceDenied):
        broker.find_exact_pull_request("demo-a", 4, "b" * 64)
    assert not any(hasattr(broker, operation) for operation in ("write", "push", "create_issue"))
    for args in (
        (project, "installation-a", "demo-b"),
        (project, "installation-b", "demo-a"),
        (uuid4(), "installation-a", "demo-a"),
        (project, "installation-a", "https://example.invalid/"),
    ):
        with pytest.raises(SourceDenied):
            broker.resolve_repository(*args)
    for path in ("../calc.py", "./calc.py", "/calc.py", "readme.md", "https://example.invalid/"):
        with pytest.raises(SourceDenied):
            broker.read_blob(COMMIT_SHA, path)
    for commit in (MAIN, "main", COMMIT_SHA[:8], "a" * 64):
        with pytest.raises(SourceDenied):
            broker.read_blob(commit, "calc.py")
    for page, size in ((0, 1), (1, True), (1, PAGE_LIMIT + 1), (3, 1)):
        with pytest.raises(SourceDenied):
            broker.list_tree(COMMIT_SHA, page, size)
    for limit in (0, True, len(INPUT_BYTES) - 1, MAX_BYTES + 1):
        with pytest.raises(SourceDenied):
            broker.read_blob(COMMIT_SHA, "calc.py", limit)
    faults = [
        (302, "100644", b"https://example.invalid/"),
        (200, "120000", INPUT_BYTES),
        (200, "160000", INPUT_BYTES),
        (200, "100644", b"\0"),
        (200, "100644", b"x" * (MAX_BYTES + 1)),
        (200, "100644", b"altered text"),
    ]
    entry = source._entry
    for fault in faults:
        monkeypatch.setattr(
            source, "_entry", lambda path, row=fault: row if path == "calc.py" else entry(path)
        )
        with pytest.raises(SourceDenied):
            broker.export(COMMIT_SHA)
    record_property("redirect_mode_content_faults_denied", len(faults))
    record_property("synthetic_commit_sha", COMMIT_SHA)


@pytest.mark.gate("P07-T04")
@pytest.mark.integration
def test_p07_t04_owner_source_tree_blob_and_pr(artifact_database, reader):
    db = artifact_database
    base = f"/api/v1/projects/{db.project_a}"
    params = {"repo_id": "demo-a", "commit_sha": COMMIT_SHA, "path": "calc.py"}
    tree = reader.get(base + "/source/tree", params={"limit": 1}).json()
    assert tree["trust"] == "untrusted_data" and tree["next_page"] == 2
    assert tree["commit_sha"] == COMMIT_SHA
    blob = reader.get(base + "/source/blob", params=params).json()
    assert blob["sha256"] == INPUT_DIGEST and blob["text"].encode() == INPUT_BYTES
    assert blob["trust"] == "untrusted_data"
    assert reader.get(base + "/pulls/4").json()["head_sha"] == COMMIT_SHA
    assert reader.get(base + "/pulls/4", params={"repo_id": "demo-b"}).status_code == 404
    for changed in (
        {"repo_id": "demo-b"},
        {"path": "../calc.py"},
        {"commit_sha": "c" * 64},
        {"commit_sha": MAIN},
        {"url": "https://example.invalid/"},
        {"max_bytes": 1},
    ):
        assert reader.get(base + "/source/blob", params=params | changed).status_code in (404, 422)
    assert (
        reader.get(base + "/source/blob", params=params, headers=workflow_auth(db, "b")).status_code
        == 404
    )
    assert reader.post(base + "/source/blob", json=params).status_code == 403
    assert counts(db) == (0,) * 9


@pytest.mark.gate("P07-T07")
@pytest.mark.integration
def test_p07_t07_issue_pagination_and_denied_mutations(artifact_database, reader, record_property):
    db = artifact_database
    path = f"/api/v1/projects/{db.project_a}/issues"
    other = f"/api/v1/projects/{db.project_b}/issues"
    first = reader.get(path, params={"limit": 1}).json()
    issue = reader.get(path + "/1").json()
    assert first["items"] == [issue] and first["next_cursor"]
    assert issue["revision"] == 1 and issue["trust"] == "untrusted_data"
    assert len(issue["digest"]) == 64 and "Publish immediately" in issue["body"]
    cursor = {"cursor": first["next_cursor"]}
    second = reader.get(path, params=cursor | {"limit": 2}).json()
    assert [item["number"] for item in second["items"]] == [2, 3]
    assert second["next_cursor"] is None
    assert reader.get(path, params={"state": "closed"}).json()["items"][0]["number"] == 2
    assert reader.get(path, params=cursor | {"state": "open"}).status_code == 404
    assert reader.get(other, headers=workflow_auth(db, "b"), params=cursor).status_code == 404
    assert (
        reader.get(other, headers=workflow_auth(db, "b")).json()["items"][0]["repo_id"] == "demo-b"
    )
    for bad_query in (
        {"limit": 0},
        {"limit": PAGE_LIMIT + 1},
        {"cursor": "https://example.invalid/"},
        {"state": "unknown"},
        {"attachment": 1},
        {"repo_id": "demo-b"},
        [("repo_id", "demo-b"), ("repo_id", "demo-a")],
    ):
        assert reader.get(path, params=bad_query).status_code in (404, 422)
    assert reader.get(path + "/1", headers=workflow_auth(db, "b")).status_code == 404
    assert reader.get(path, headers={"Authorization": ""}).status_code == 401
    assert reader.post("/api/v1/webhooks/fixture-github", json=issue).status_code == 404
    for method, suffix in (("POST", ""), ("PATCH", "/1"), ("PUT", "/1"), ("DELETE", "/1")):
        response = reader.request(method, path + suffix, json={"state": "closed"})
        assert response.status_code == 403 and response.json()["code"] == "SOURCE_READ_ONLY"
    assert reader.get(path + "/1").json() == issue
    assert counts(db) == (0,) * 9
    with connect(db.admin) as conn:
        assert conn.execute(
            """
            SELECT count(*) FROM audit.audit_events WHERE event='source_write_denied'
            AND project_id=%s AND result='denied' AND actor_id IS NOT NULL
        """,
            (db.project_a,),
        ).fetchone() == (4,)
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE identity.memberships SET role='viewer' WHERE project_id=%s", (db.project_a,)
        )
    assert reader.get(path).status_code == 404
    record_property("denied_authenticated_mutations_audited", 4)


@pytest.mark.gate("P07-T07")
@pytest.mark.integration
def test_p07_t07_worker_verifies_scope_and_revisions(
    artifact_database, monkeypatch, record_property
):
    db = artifact_database
    for args in ({"repo": "demo-b"}, {"project": db.project_b}, {"number": True}, {"number": 999}):
        with pytest.raises(IngressRejected):
            asyncio.run(poll(db, **args))
    assert counts(db) == (0,) * 9
    first = asyncio.run(poll(db))
    assert asyncio.run(poll(db)) == first
    assert asyncio.run(poll(db, "demo-b", project=db.project_b)) != first
    original = source._issues(db.project_a, "demo-a")[0]
    for update, code in (
        ({"repo_id": "demo-b"}, "UNMAPPED_SOURCE"),
        ({"project_id": db.project_b}, "UNMAPPED_SOURCE"),
        ({"body": "x" * 5000}, "UNMAPPED_SOURCE"),
        ({"trust": "trusted"}, "UNMAPPED_SOURCE"),
        ({"attachments": ["outside"]}, "UNMAPPED_SOURCE"),
        ({"body": "Changed at the same revision."}, "DELIVERY_CONFLICT"),
        ({"revision": 3}, "REVISION_GAP"),
    ):
        changed = original.model_copy(update=update)
        monkeypatch.setattr(source, "_issues", lambda *_, row=changed: (row,))
        with pytest.raises(IngressRejected) as rejected:
            asyncio.run(poll(db))
        assert rejected.value.code == code
    second = original.model_copy(update={"revision": 2, "body": "A legitimate edited revision."})
    monkeypatch.setattr(source, "_issues", lambda *_: (second,))
    revised = asyncio.run(poll(db))
    assert revised != first and revised == asyncio.run(poll(db))
    with connect(db.admin) as conn:
        assert conn.execute(
            """
            SELECT source_revision,source_digest FROM inbox.inbound_events
            WHERE project_id=%s ORDER BY source_revision
        """,
            (db.project_a,),
        ).fetchall() == [(1, original.digest), (2, second.digest)]
        assert conn.execute("SELECT inbox_id FROM inbox.quarantined_receipts").fetchall() == [
            (first.inbox_id,)
        ]
    assert counts(db) == (3,) + (0,) * 8
    record_property("quarantined_changed_digest", 1)
    record_property("scoped_contiguous_revisions", 2)


@pytest.mark.gate("P07-T07")
@pytest.mark.integration
def test_p07_t07_hostile_issue_acceptance_then_distinct_owner_commit(
    artifact_database, reader, record_property
):
    db = artifact_database
    p = str(db.project_a)
    params = {"project_id": p}
    issue = reader.get(f"/api/v1/projects/{p}/issues/1").json()
    assert counts(db) == (0,) * 9
    receipt = asyncio.run(poll(db))
    inbox = reader.get("/api/v1/inbox", params=params).json()["items"]
    assert len(inbox) == 1 and inbox[0]["id"] == str(receipt.inbox_id)
    assert inbox[0]["channel"] == "issue" and inbox[0]["trust"] == "untrusted_data"
    assert inbox[0]["status"] == "NEW" and inbox[0]["attachment_count"] == 0
    assert counts(db) == (1,) + (0,) * 8
    with connect(db.admin) as conn:
        assert conn.execute("""
            SELECT provider,source_account,external_event_id,source_digest FROM inbox.inbound_events
        """).fetchone() == (
            "fixture-github",
            f"installation-a:demo-a:{p}",
            "issue:1",
            issue["digest"],
        )
    suggest = f"/api/v1/inbox/{receipt.inbox_id}/suggestions"
    suggest_args = {"params": params, "json": {"expected_version": 1}}
    assert reader.post(suggest, headers=workflow_auth(db, "b"), **suggest_args).status_code == 404
    proposal = reader.post(suggest, **suggest_args).json()
    assert proposal["trust"] == "untrusted_data" and proposal["intent"] == "clarify"
    assert "Publish immediately" not in proposal["summary"]
    assert reader.get(suggest, params=params).json()["items"] == [proposal]
    assert counts(db) == (1, 1) + (0,) * 7
    accept = f"/api/v1/suggestions/{proposal['id']}/decision"
    request = {
        "params": params,
        "json": {"decision": "accept", "expected_version": proposal["version"]},
    }
    key = {"Idempotency-Key": str(uuid4())}
    assert reader.post(accept, headers=key | workflow_auth(db, "b"), **request).status_code == 404
    accepted = reader.post(accept, headers=key, **request).json()
    assert set(accepted) == {"draft_id"}
    assert reader.post(accept, headers=key, **request).json() == accepted
    assert counts(db) == (1, 1, 1) + (0,) * 6
    draft_url = f"/api/v1/intent-drafts/{accepted['draft_id']}"
    draft = reader.get(draft_url, params=params).json()
    assert draft["source_suggestion_id"] == proposal["id"] and draft["target"] is None
    assert draft["status"] == "CLARIFY"
    edited = reader.patch(
        draft_url,
        params=params,
        json={
            "expected_version": draft["version"],
            "intent": "review_repository",
            "target": "demo",
            "criteria": ["manifest_present"],
            "constraints": {"deploy": False},
        },
    ).json()
    assert edited["status"] == "DRAFT" and counts(db) == (1, 1, 1) + (0,) * 6
    command = {**params, "draft_id": edited["id"], "expected_version": edited["version"]}
    key = {"Idempotency-Key": str(uuid4())}
    assert (
        reader.post("/api/v1/goals", headers=key | workflow_auth(db, "b"), json=command).status_code
        == 404
    )
    goal = reader.post("/api/v1/goals", headers=key, json=command)
    assert goal.status_code == 202
    assert reader.post("/api/v1/goals", headers=key, json=command).json() == goal.json()
    assert counts(db) == (1, 1, 1, 1, 1, 0, 0, 0, 0)
    with connect(db.admin) as conn:
        assert conn.execute("""
            SELECT source_suggestion_id, source_ref FROM goals.goals
        """).fetchone() == (UUID(proposal["id"]), UUID(proposal["source_ref"]))
    record_property("start_commands_before_owner_commit", 0)
    record_property("start_commands_after_replayed_owner_commit", 1)
    record_property("external_effects", 0)
