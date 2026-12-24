"""P07 owner-only artifact ports against disposable PostgreSQL and local fixtures."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command as migrate
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from p05_support import command, scoped
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.artifact_service import (
    ArtifactChain,
    ArtifactDenied,
    ArtifactService,
    ArtifactUnavailable,
    retention,
)
from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import TaskRequest
from common.actor import Actor, ProjectScope
from common.catalog import CatalogDenied, CatalogReadRequest
from common.runtime_fixture import PATCH_BYTES, PATCH_DIGEST
from executor.service import Executor
from integrations.fake_provider import FakeMode, FakeProvider
from integrations.object_store import BlobError, FixtureBlobStore

pytestmark = [pytest.mark.integration, pytest.mark.security]


def scope_of(db, owner="a"):
    project = db.project_a if owner == "a" else db.project_b
    with connect(db.admin) as conn:
        actor = conn.execute(
            "SELECT actor_id FROM identity.memberships WHERE project_id=%s", (project,)
        ).fetchone()[0]
    return ProjectScope(project, Actor(actor))


@asynccontextmanager
async def worker(db, store):
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    try:
        yield ArtifactService(engine, store)
    finally:
        await engine.dispose()


def catalog(owner, kind="package"):
    name, payload = (
        ("demo_dep", b"buddy synthetic dependency payload\n")
        if kind == "package"
        else ("demo_tool", b"buddy synthetic tool record\n")
    )
    return CatalogReadRequest(
        schema_version=2,
        project_id=str(owner.project_id),
        kind=kind,
        catalog_id=f"fixture_{kind}s",
        namespace="fixture",
        name=name,
        version="1.0.0",
        operation="get_artifact",
        expected_sha256=sha256(payload).hexdigest(),
        max_bytes=len(payload),
    ), payload


class Probe(FixtureBlobStore):
    gets = 0

    def get(self, key, evidence):
        self.gets += 1
        return super().get(key, evidence)


@pytest.mark.gate("P07-T05")
def test_p07_t05_acl_before_get_download_corruption_and_size(
    artifact_database, monkeypatch, record_property
):
    db = artifact_database
    owner = scope_of(db)
    store = Probe()
    query, payload = catalog(owner)

    async def seed():
        async with worker(db, store) as service:
            for content, media, digest in [
                (b"x" * 1_048_577, "text/x-diff", "0" * 64),
                (b"", "text/x-diff", "0" * 64),
                (PATCH_BYTES, "text/html", PATCH_DIGEST),
                (PATCH_BYTES, "text/x-diff", "0" * 64),
                (b"/../patch", "text/x-diff", sha256(b"/../patch").hexdigest()),
                (b"{}", "application/json", sha256(b"{}").hexdigest()),
            ]:
                with pytest.raises(ArtifactDenied):
                    await service.stage(owner, content, media_type=media, expected_sha256=digest)
            assert not store.objects
            return await service.register_catalog(owner, query)

    key = asyncio.run(seed())
    ref = next(iter(store.objects))
    path = f"/api/v1/artifacts/{key}"
    options = {"headers": workflow_auth(db), "params": {"project_id": str(db.project_a)}}
    with TestClient(create_app(db.settings, db.gateway, artifact_store=store)) as client:
        before = store.gets
        for url in [path, path + "/download"]:
            assert client.get(url, params=options["params"]).status_code == 401
            for who, project in [("b", db.project_a), ("b", db.project_b), ("a", db.project_b)]:
                reply = client.get(
                    url, headers=workflow_auth(db, who), params={"project_id": str(project)}
                )
                assert reply.status_code == 404 and ref not in reply.text
            assert client.post(url, **options).status_code == 405
        assert store.gets == before
        meta = client.get(path, **options)
        assert meta.status_code == 200 and meta.json()["catalog"]["name"] == query.name
        assert meta.json()["sha256"] == query.expected_sha256
        assert not any(x in meta.text for x in (ref, "object_ref", "key_ref", "fixture.simulated"))
        ok = client.get(path + "/download", **options)
        assert ok.status_code == 200 and ok.content == payload
        assert ok.headers["content-type"] == "application/octet-stream"
        assert ok.headers["content-disposition"].startswith("attachment;")
        assert ok.headers["x-content-type-options"] == "nosniff"
        assert ok.headers["cache-control"] == "no-store"
        # Bypass only the fake adapter's check: the service still verifies bytes.
        for invalid in (b"x" * len(payload), b"z" * 1_048_577):
            monkeypatch.setattr(store, "get", lambda key, evidence, b=invalid: b)
            rejected = client.get(path + "/download", **options)
            assert rejected.status_code == 503 and rejected.json()["code"] == "ARTIFACT_UNAVAILABLE"

        def revoke(key, evidence):
            with connect(db.admin) as conn:
                conn.execute(
                    "UPDATE identity.memberships SET active=false WHERE actor_id=%s",
                    (owner.actor.id,),
                )
            return payload

        monkeypatch.setattr(store, "get", revoke)
        assert client.get(path + "/download", **options).status_code == 404
    with connect(db.admin) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM audit.audit_events WHERE event='artifact_read' AND result='denied'"
            ).fetchone()[0]
            >= 7
        )
        # Integrity/storage failures after an authorized check are withheld, not denials.
        assert conn.execute(
            """SELECT count(*),count(*) FILTER (WHERE target_id=%s AND project_id=%s)
               FROM audit.audit_events WHERE event='artifact_read' AND result='quarantined'""",
            (key, db.project_a),
        ).fetchone() == (2, 2)
    record_property("foreign_object_gets", 0)
    record_property("revoked_during_io", "denied")


def age(db, *ids):
    # Only the disposable migrator can simulate elapsed time. All triggers stay active.
    with connect(db.admin) as conn:
        conn.execute(
            """
            UPDATE artifacts.artifacts SET updated_at=now()-interval '16 minutes',
              retain_until=now()-interval '1 minute' WHERE id=ANY(%s)
        """,
            (list(ids),),
        )


@pytest.mark.gate("P07-T06")
def test_retention_preview_is_bounded_scoped_repeatable_and_read_only(artifact_database):
    db = artifact_database
    owner, other = scope_of(db), scope_of(db, "b")
    store = FixtureBlobStore()
    query, _ = catalog(owner)

    def snapshot():
        with connect(db.admin) as conn:
            return (
                conn.execute(
                    "SELECT id,state,updated_at FROM artifacts.artifacts ORDER BY id"
                ).fetchall(),
                conn.execute("SELECT count(*) FROM audit.audit_events").fetchone(),
                dict(store.objects),
            )

    async def run():
        async with worker(db, store) as service:

            async def preview(scope=owner, *, mode=store.mode, limit=50):
                return await retention.preview(service.engine, scope, mode=mode, limit=limit)

            zero = retention.CleanupPreview(0, 0, 0, False)
            staged = await service.stage(
                owner, PATCH_BYTES, media_type="text/x-diff", expected_sha256=PATCH_DIGEST
            )
            ready = await service.register_catalog(owner, query)
            held = await service.register_catalog(owner, query)
            pending = await service.register_catalog(owner, query)
            await service.hold(owner, held, "audit")
            assert await preview() == zero
            age(db, staged.artifact_id, ready, held, pending)
            with connect(db.worker) as conn:
                conn.execute(
                    "UPDATE artifacts.artifacts SET state='deleting' WHERE id=%s", (pending,)
                )
            before = snapshot()
            assert await preview() == retention.CleanupPreview(1, 1, 1, False)
            assert await preview(limit=3) == await preview()
            short = await preview(limit=1)
            assert short.has_more and short.stale_staged + short.expired_ready + short.deleting == 1
            assert await preview(other) == await preview(mode="managed_key") == zero
            with pytest.raises(ArtifactDenied):
                await preview(ProjectScope(owner.project_id, other.actor))
            with pytest.raises(ArtifactDenied):
                await preview(mode="not-a-backend")
            for bad_limit in (0, 101, True):
                with pytest.raises(ArtifactDenied):
                    await preview(limit=bad_limit)
            assert snapshot() == before

    asyncio.run(run())


def expire_after_30_days(db, *ids):
    # Only the disposable migrator can simulate elapsed time: created 31 days ago,
    # so the 30-day retention deadline passed a day ago. All triggers stay active.
    with connect(db.admin) as conn:
        conn.execute(
            """
            UPDATE artifacts.artifacts SET created_at=now()-interval '31 days',
              retain_until=now()-interval '1 day' WHERE id=ANY(%s)
        """,
            (list(ids),),
        )


@pytest.mark.gate("P07-T06")
def test_kept_artifacts_stay_readable_after_30_days_and_unkept_ones_expire(
    artifact_database,
):
    """E-M7: a hold or an evidence link keeps an artifact readable past retain_until."""
    db = artifact_database
    # The gateway row policy that keeps them readable is migration 0034.
    migrate.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    owner = scope_of(db)
    store = FixtureBlobStore()
    query, payload = catalog(owner)

    async def seed():
        async with worker(db, store) as service:
            acts = GoalActivities(service.engine, artifacts=service)
            goal = create_workflow_goal(db)
            await acts.load_plan(str(goal))
            assert (await acts.run_task(TaskRequest(str(goal), 1, "inspect"))).verified
            [linked] = await service.goal_refs(owner, goal)
            held = await service.register_catalog(owner, query)
            unheld = await service.register_catalog(owner, query)
            await service.hold(owner, held, "audit")
            return goal, linked, held, unheld, await service.download(owner, linked)

    goal, linked, held, unheld, evidence = asyncio.run(seed())
    expire_after_30_days(db, linked, held, unheld)

    async def worker_reads():
        async with worker(db, store) as service:
            assert (await service.metadata(owner, held)).artifact_id == held
            assert await service.download(owner, held) == payload
            assert await service.read_catalog(owner, held, query) == payload
            assert await service.download(owner, linked) == evidence
            assert await service.goal_refs(owner, goal) == [linked]
            for read in (service.metadata, service.download):
                with pytest.raises(ArtifactDenied):
                    await read(owner, unheld)
            # A late hold cannot revive an expired, unkept artifact; a kept one may gain one.
            with pytest.raises(ArtifactDenied):
                await service.hold(owner, unheld, "audit")
            await service.hold(owner, held, "verification")
            # The database itself refuses a direct late hold from the worker role.
            with connect(db.worker) as conn, pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(
                    "INSERT INTO artifacts.holds (artifact_id,project_id,actor_id,reason)"
                    " SELECT id,project_id,actor_id,'audit' FROM artifacts.artifacts"
                    " WHERE id=%s",
                    (unheld,),
                )
            # Kept artifacts are still excluded from cleanup; the unkept one goes.
            assert await service.cleanup(owner) == 1
            assert (await service.metadata(owner, held)).artifact_id == held

    asyncio.run(worker_reads())
    # The gateway's row policy itself, not only the service query, shows kept rows.
    with connect(db.gateway) as conn:
        visible = conn.execute(
            "SELECT id FROM artifacts.artifacts WHERE id=ANY(%s) ORDER BY id",
            ([linked, held, unheld],),
        ).fetchall()
    assert visible == sorted([(linked,), (held,)])
    options = {"headers": workflow_auth(db), "params": {"project_id": str(db.project_a)}}
    with TestClient(create_app(db.settings, db.gateway, artifact_store=store)) as client:
        for key, content in ((held, payload), (linked, evidence)):
            meta = client.get(f"/api/v1/artifacts/{key}", **options)
            assert meta.status_code == 200 and meta.json()["artifact_id"] == str(key)
            ok = client.get(f"/api/v1/artifacts/{key}/download", **options)
            assert ok.status_code == 200 and ok.content == content
            # Another owner still cannot read a kept artifact.
            for who, project in [("b", db.project_a), ("b", db.project_b)]:
                denied = client.get(
                    f"/api/v1/artifacts/{key}",
                    headers=workflow_auth(db, who),
                    params={"project_id": str(project)},
                )
                assert denied.status_code == 404
        listed = client.get(f"/api/v1/goals/{goal}/artifacts", **options)
        assert listed.status_code == 200 and listed.json() == [str(linked)]
        for url in (f"/api/v1/artifacts/{unheld}", f"/api/v1/artifacts/{unheld}/download"):
            assert client.get(url, **options).status_code == 404


@pytest.mark.gate("P07-T06")
@pytest.mark.gate("P07-T11")
@pytest.mark.chaos
def test_p07_t06_ambiguous_upload_orphan_grace_holds_cleanup_resume(
    artifact_database, monkeypatch, record_property
):
    db = artifact_database
    owner = scope_of(db)
    store = FixtureBlobStore()
    request, _ = catalog(owner)

    async def run():
        async with worker(db, store) as service:
            with monkeypatch.context() as patch:
                put = store.put

                def interrupted(key, content):
                    put(key, content)
                    raise BlobError()

                patch.setattr(store, "put", interrupted)
                with pytest.raises(ArtifactUnavailable):
                    await service.stage(
                        owner, PATCH_BYTES, media_type="text/x-diff", expected_sha256=PATCH_DIGEST
                    )
            assert len(store.objects) == 1
            with connect(db.admin) as conn:
                orphan = conn.execute(
                    "SELECT id FROM artifacts.artifacts WHERE state='staged'"
                ).fetchone()[0]
            with pytest.raises(ArtifactDenied):
                await service.download(owner, orphan)
            expiring = await service.register_catalog(owner, request)
            held = await service.register_catalog(owner, request)
            await service.hold(owner, held, "audit")
            assert await service.cleanup(owner) == 0
            age(db, orphan, held, expiring)
            assert await service.cleanup(scope_of(db, "b")) == 0
            assert len(store.objects) == 3
            with monkeypatch.context() as patch:

                def lost_reply(key):
                    store.objects.pop(key)
                    raise BlobError()

                patch.setattr(store, "delete", lost_reply)
                with pytest.raises(ArtifactUnavailable):
                    await service.cleanup(owner, limit=1)
            assert len(store.objects) == 2
            assert await service.cleanup(owner) == 2
            assert await service.cleanup(owner) == 0 and len(store.objects) == 1
            with connect(db.admin) as conn:
                assert conn.execute(
                    "SELECT id FROM artifacts.artifacts WHERE state='ready'"
                ).fetchall() == [(held,)]
                assert conn.execute(
                    "SELECT count(*) FROM artifacts.artifacts WHERE state='deleted' AND deleted_at IS NOT NULL"
                ).fetchone() == (2,)
                assert conn.execute(
                    "SELECT count(*) FROM audit.audit_events WHERE event='artifact_deleted'"
                ).fetchone() == (2,)
                assert conn.execute(
                    "SELECT count(*) FROM audit.audit_events WHERE event='artifact_staged'"
                ).fetchone() == (3,)

    asyncio.run(run())
    record_property("orphan_and_unheld_deleted", 2)
    record_property("audit_held_retained", 1)


@pytest.mark.gate("P07-T11")
def test_p07_t11_catalog_exact_digest_and_scope(artifact_database, record_property):
    db = artifact_database
    owner = scope_of(db)
    other = scope_of(db, "b")
    store = Probe()

    async def run():
        async with worker(db, store) as service:
            for kind in ("package", "tool"):
                query, payload = catalog(owner, kind)
                key = await service.register_catalog(owner, query)
                assert await service.read_catalog(owner, key, query) == payload
                before = store.gets
                for update in (
                    {"expected_sha256": "f" * 64},
                    {"name": "other"},
                    {"version": "latest"},
                    {"max_bytes": len(payload) - 1},
                    {"project_id": str(other.project_id)},
                ):
                    bad = query.model_copy(update=update)
                    with pytest.raises(CatalogDenied):
                        await service.register_catalog(owner, bad)
                    with pytest.raises(ArtifactDenied):
                        await service.read_catalog(owner, key, bad)
                with pytest.raises(ArtifactDenied):
                    await service.read_catalog(other, key, catalog(other, kind)[0])
                assert store.gets == before
                ref = next(k for k in store.objects if k.startswith(query.expected_sha256))
                store.objects[ref] = b"x" * len(payload)
                with pytest.raises(ArtifactUnavailable):
                    await service.read_catalog(owner, key, query)
        assert len(store.objects) == 2

    asyncio.run(run())
    record_property("verified_before_registration", ["package", "tool"])


@pytest.mark.gate("P07-T08")
@pytest.mark.gate("P07-T11")
def test_p07_t08_verified_action_exact_immutable_lineage_and_unknown_hold(
    artifact_database, record_property
):
    db = artifact_database
    owner = scope_of(db)
    foreign = scope_of(db, "b")
    store = FixtureBlobStore()
    link_schema = Draft202012Validator(
        json.loads((ROOT / "contracts/artifact-link.schema.json").read_text())
    )

    async def run():
        async with worker(db, store) as service:
            acts = GoalActivities(
                service.engine, fixture=FixtureBehavior(fake_publish=True), artifacts=service
            )

            async def propose():
                goal = create_workflow_goal(db)
                await acts.load_plan(str(goal))
                for name in ("inspect", "verify"):
                    assert (await acts.run_task(TaskRequest(str(goal), 1, name))).verified
                snapshot = await acts.refresh_goal(str(goal))
                assert snapshot.action_state == "NEEDS_APPROVAL"
                # Retry must return the identical proposal and no extra links.
                assert (await acts.refresh_goal(str(goal))).action_id == snapshot.action_id
                return goal, UUID(snapshot.action_id)

            open_goal, open_action = await propose()
            listing = uuid4()
            open_refs = await service.goal_refs(owner, open_goal, trace=listing)
            assert len(open_refs) == 2
            with connect(db.admin) as conn:
                # The listing audits each disclosed artifact, never the goal id.
                assert sorted(
                    conn.execute(
                        "SELECT target_id FROM audit.audit_events WHERE trace_id=%s", (listing,)
                    ).fetchall()
                ) == sorted((ref,) for ref in open_refs)
            age(db, *open_refs)
            assert await retention.preview(
                service.engine, owner, mode=store.mode
            ) == retention.CleanupPreview(0, 0, 0, False)
            assert await service.cleanup(owner) == 0
            assert len(store.objects) == 2
            goal, action = await propose()
            with connect(db.admin) as conn:
                rows = conn.execute(
                    """
                    SELECT l.artifact_id,l.task_id,l.attempt_id,l.outcome_id,l.sha256
                    FROM artifacts.links l WHERE l.goal_id=%s AND link_type='OUTCOME' ORDER BY task_id
                """,
                    (goal,),
                ).fetchall()
            assert len(rows) == 2
            (
                (prior, _, prior_attempt, prior_outcome, prior_digest),
                (key, task, attempt, outcome, digest),
            ) = rows
            assert task == "verify"
            chain = ArtifactChain(goal, 1, task, attempt, outcome, action)
            content = await service.read_verified(owner, chain, digest)
            assert sha256(content).hexdigest() == digest and content != digest.encode()
            assert json.loads(content)["dependencies"] == {"inspect": prior_digest}
            for invalid in (
                replace(chain, goal_id=open_goal),
                replace(chain, revision=2),
                replace(chain, task_id="inspect"),
                replace(chain, attempt_id=prior_attempt),
                replace(chain, outcome_id=prior_outcome),
                replace(chain, action_id=open_action),
            ):
                with pytest.raises(ArtifactDenied):
                    await service.read_verified(owner, invalid, digest)
                with pytest.raises(ArtifactDenied):
                    async with service.engine.begin() as conn:
                        await service.link_action(conn, owner, invalid, digest)

            async with service.engine.begin() as conn:
                for who, wrong in ((owner, prior_digest), (foreign, digest)):
                    with pytest.raises(ArtifactDenied):
                        await service.link_action(conn, who, chain, wrong)
            # Staging alone cannot switch approved evidence or leave ready rows on failure.
            staged = await service.stage(
                owner, PATCH_BYTES, media_type="text/x-diff", expected_sha256=PATCH_DIGEST
            )
            async with service.engine.begin() as conn:
                for invalid in (
                    staged,
                    replace(staged, scope=foreign),
                    replace(staged, artifact_id=key),
                ):
                    with pytest.raises(ArtifactDenied):
                        await service.finalize(conn, invalid, chain)
            with pytest.raises(ArtifactDenied):
                await service.metadata(owner, staged.artifact_id)

            with TestClient(create_app(db.settings, db.gateway, artifact_store=store)) as api:
                options = scoped(db)
                refs = api.get(f"/api/v1/goals/{goal}/artifacts", **options)
                assert refs.status_code == 200 and set(refs.json()) == {str(key), str(prior)}
                assert (
                    api.get(f"/api/v1/goals/{goal}/artifacts", **scoped(db, "b")).status_code == 404
                )
                view = api.get(f"/api/v1/artifacts/{key}", **options).json()
                assert view["revision"] == 1 and len(view["links"]) == 5
                for link in view["links"]:
                    link_schema.validate(link)
                    assert link["sha256"] == digest and link["artifact_id"] == str(key)
                assert {link["link_type"]: link["subject_id"] for link in view["links"]} == {
                    "goal": str(goal),
                    "task": "verify",
                    "attempt": str(attempt),
                    "outcome": str(outcome),
                    "action": str(action),
                }
                path = f"/api/v1/actions/{action}"
                preview = api.get(path, **options).json()
                assert preview["action"]["payload"]["artifact_sha256"] == digest
                options["headers"]["Idempotency-Key"] = str(uuid4())
                assert (
                    api.post(path + "/approval", json=command(preview), **options).status_code
                    == 202
                )
            # Neither worker nor gateway can rewrite immutable evidence after approval.
            for role in (db.worker, db.gateway):
                with connect(role, autocommit=True) as conn:
                    for statement in (
                        "UPDATE artifacts.artifacts SET sha256=repeat('f',64) WHERE id=%s",
                        "DELETE FROM artifacts.links WHERE artifact_id=%s",
                        "UPDATE artifacts.links SET sha256=repeat('f',64) WHERE artifact_id=%s",
                    ):
                        with pytest.raises(psycopg.errors.InsufficientPrivilege):
                            conn.execute(statement, (key,))
            assert (await acts.refresh_goal(str(goal))).action_state == "APPROVED"
            executor = create_async_engine(db.executor.url(), hide_parameters=True)
            try:
                result = await Executor(
                    executor, FakeProvider(db.provider.url(), FakeMode.UNKNOWN)
                ).execute(str(action))
                assert result == "UNKNOWN"
            finally:
                await executor.dispose()
            # Historical owner review != a live verification result for an action.
            with connect(db.admin) as conn:
                conn.execute(
                    "UPDATE tasks.task_results SET valid_until=now()-interval '1 second' WHERE id=%s",
                    (outcome,),
                )
            with pytest.raises(ArtifactDenied):
                await service.read_verified(owner, chain, digest)
            assert await service.download(owner, key) == content
            age(db, prior, key)
            assert await service.cleanup(owner) == 0
            # E-M7: linked evidence past its retention deadline stays readable and listed.
            assert await service.download(owner, key) == content
            assert set(await service.goal_refs(owner, goal)) == {key, prior}
            with connect(db.admin) as conn:
                assert conn.execute(
                    "SELECT state FROM executor.action_ledger WHERE action_id=%s", (action,)
                ).fetchone() == ("UNKNOWN",)
                assert conn.execute(
                    "SELECT state FROM policy.action_proposals WHERE id=%s", (open_action,)
                ).fetchone() == ("NEEDS_APPROVAL",)
                assert conn.execute(
                    "SELECT action_hash FROM policy.approvals WHERE action_id=%s", (action,)
                ).fetchone() == (preview["action_hash"],)
                assert conn.execute(
                    "SELECT count(*) FROM artifacts.artifacts WHERE state='ready'"
                ).fetchone() == (4,)
                assert conn.execute("SELECT count(*) FROM artifacts.links").fetchone() == (18,)
            with connect(db.worker, autocommit=True) as conn:
                with pytest.raises(psycopg.errors.ForeignKeyViolation):
                    conn.execute(
                        "UPDATE artifacts.artifacts SET state='deleting' WHERE id=%s", (key,)
                    )
            assert all(
                any(ref.endswith(x.hex) for ref in store.objects) for x in (*open_refs, prior, key)
            )

    asyncio.run(run())
    record_property("durable_liabilities_protected", ["NEEDS_APPROVAL", "UNKNOWN"])
    record_property("verified_link_types", 5)
