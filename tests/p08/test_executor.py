"""Executor gates against disposable role-separated SQL, managed blobs and the closed Git host."""

import asyncio
from hashlib import sha256
from uuid import uuid4

import pytest
from conftest import connect
from p05_support import command, scoped
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.policy.canonical import parse_action
from buddy.policy.engine import Outcome, evaluate, load_context
from executor import resource_claims
from executor.service import Executor
from executor.worker import Activities
from integrations.fake_provider import FakeProvider
from integrations.github.objects import BASE_SHA, COMMIT_SHA
from integrations.github.write_adapter import GitWriteAdapter
from integrations.provider_types import FakeMode

pytestmark = [pytest.mark.integration, pytest.mark.security]


class Observed(GitWriteAdapter):
    def __init__(self, db, mode):
        super().__init__(db.provider.url(), mode)
        self.sends = []
        self.reads = []

    async def execute(self, action, target, digest, fence):
        self.sends.append((action.action_id, target, digest, fence))
        return await super().execute(action, target, digest, fence)

    async def reconcile(self, action, target, digest, fence):
        self.reads.append((action.action_id, target, digest, fence))
        return await super().reconcile(action, target, digest, fence)


def rows(db, sql, *params):
    with connect(db.admin) as admin:
        return admin.execute(sql, params).fetchall()


@pytest.mark.gate("P08-T03")
@pytest.mark.gate("P08-T01")
@pytest.mark.chaos
def test_lost_branch_and_pr_replies_two_workers_exact_read_only(
    github_database, encrypted_blobs, record_property
):
    db = github_database
    git = Observed(db, FakeMode.COMMIT_THEN_TIMEOUT)

    async def race(p, peer):
        goal = await p.create()
        env = p.environments[goal]
        first, second = Activities(p.executor), Activities(peer)
        off = Activities(Executor(peer.engine, peer.provider))
        for count, operation in enumerate(
            ("github.publish_branch", "github.create_pull_request"), 1
        ):
            aid = await p.propose(goal, approve=True)
            key = str(aid)
            view = p.preview(aid)
            action = parse_action(view["action"])
            assert action.payload.operation == operation
            target = action.payload.target_id
            assert await env.run(off.execute_action, key) == "DENIED"
            assert len(git.sends) == count - 1
            assert await env.run(first.execute_action, key) == "UNKNOWN"
            assert await env.run(off.reconcile_action, key) == "UNKNOWN"
            assert rows(
                db,
                """SELECT state,receipt_digest,reconcile_count FROM executor.action_ledger
                   WHERE action_id=%s""",
                aid,
            ) == [("UNKNOWN", None, 0)]
            retry = await asyncio.gather(
                env.run(first.execute_action, key), env.run(second.execute_action, key)
            )
            assert retry == ["UNKNOWN", "UNKNOWN"]
            results = await asyncio.gather(
                env.run(first.reconcile_action, key), env.run(second.reconcile_action, key)
            )
            assert "SUCCEEDED" in results and set(results) <= {"RECONCILING", "SUCCEEDED"}
            assert await env.run(second.execute_action, key) == "SUCCEEDED"
            assert len(git.sends) == len(git.reads) == count and git.sends == git.reads
            digest = view["action_hash"]
            receipt = sha256(f"github:v1\0{key}\0{target}\0{digest}".encode()).hexdigest()
            assert rows(
                db,
                """
                SELECT l.state,l.attempt_no,l.reconcile_count,l.receipt_digest,l.external_ref,
                       e.commit_sha,e.action_hash,e.target_key,e.operation,e.receipt_digest
                FROM executor.action_ledger l JOIN fake_provider.github_effects e
                    USING (action_id,fence) WHERE l.action_id=%s""",
                aid,
            ) == [
                (
                    "SUCCEEDED",
                    1,
                    1,
                    receipt,
                    f"github:{key}:{COMMIT_SHA}",
                    COMMIT_SHA,
                    digest,
                    target,
                    operation,
                    receipt,
                )
            ]
            with p._api() as api:
                response = api.get(f"/api/v1/actions/{aid}/receipt", **scoped(db))
                assert response.status_code == 200 and response.json()["receipt_digest"] == receipt
        assert rows(db, "SELECT 1 FROM executor.resource_claims") == []
        assert rows(db, "SELECT 1 FROM fake_provider.effects") == []
        assert rows(db, "SELECT count(*) FROM fake_provider.github_effects") == [(2,)]

    async def scenario():
        engine = create_async_engine(db.executor.url(), hide_parameters=True)
        try:
            async with publication(db, encrypted_blobs, github=git) as p:
                peer = Executor(engine, FakeProvider(db.provider.url()), github=git)
                await race(p, peer)
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    record_property("lost_ack_effects", len(git.sends))
    record_property("exact_readbacks", len(git.reads))
    record_property("workers", 2)


@pytest.mark.gate("P08-T07")
@pytest.mark.chaos
@pytest.mark.parametrize("operation", ["github.publish_branch", "github.create_pull_request"])
def test_two_goals_claim_same_physical_target_conflict_quarantined(
    github_database, encrypted_blobs, record_property, operation
):
    db = github_database
    git = Observed(db, FakeMode.COMMIT_THEN_TIMEOUT)

    async def scenario():
        async with publication(db, encrypted_blobs, github=git) as p:
            one, two = await p.create(), await p.create()
            assert one != two
            if operation == "github.create_pull_request":
                for goal in (one, two):
                    prior = await p.propose(goal, approve=True)
                    assert await p.executor.execute(str(prior)) == "UNKNOWN"
                    assert await p.executor.reconcile(str(prior)) == "SUCCEEDED"
            offset = len(git.sends)
            assert offset == len(git.reads)
            first, second = await p.propose(one, approve=True), await p.propose(two, approve=True)
            a, b = [parse_action(p.preview(key)["action"]) for key in (first, second)]
            assert a.payload.operation == b.payload.operation == operation
            assert a.payload.base_sha == b.payload.base_sha == BASE_SHA
            assert a.payload.target_id != b.payload.target_id
            assert await p.executor.execute(str(first)) == "UNKNOWN"
            # Normal branches contain the full goal UUID. Deliberately present the
            # second goal's conflicting target to both independent guards without
            # weakening production policy to make two identical branches approvable.
            collision = b.model_dump()
            if operation == "github.publish_branch":
                collision["payload"].update(branch=a.payload.branch, commit_sha="0" * 40)
            else:
                collision["payload"].update(head_branch=a.payload.head_branch, head_sha="0" * 40)
            conflicting = parse_action(collision)
            target = conflicting.payload.target_id
            assert target == a.payload.target_id

            async def refused():
                async with p.executor.engine.begin() as conn:
                    context = await load_context(conn, conflicting)
                    assert evaluate(conflicting, context).outcome is Outcome.DENY
                    await resource_claims.lock_target(conn, target)
                    assert await resource_claims.acquire(conn, target, second) is None

            await refused()
            assert rows(
                db,
                "SELECT action_id,quarantined FROM executor.resource_claims WHERE resource_key=%s",
                target,
            ) == [(first, True)]
            # Independent administrator simulates unexpected provider drift after ACK loss.
            with connect(db.admin) as admin:
                assert (
                    admin.execute(
                        "UPDATE fake_provider.github_effects SET commit_sha=repeat('0',40) WHERE action_id=%s",
                        (first,),
                    ).rowcount
                    == 1
                )
            assert await p.executor.reconcile(str(first)) == "UNKNOWN"
            assert await p.executor.reconcile(str(first)) == "MANUAL_REVIEW"
            assert await p.executor.reconcile(str(first)) == "MANUAL_REVIEW"
            assert await p.executor.execute(str(first)) == "MANUAL_REVIEW"
            await refused()
            assert len(git.sends) == offset + 1 and len(git.reads) == offset + 2
            assert await p.executor.execute(str(second)) == "UNKNOWN"
            assert await p.executor.reconcile(str(second)) == "SUCCEEDED"
            assert rows(
                db,
                """
                SELECT l.action_id,l.state,c.quarantined,e.commit_sha
                FROM executor.action_ledger l JOIN fake_provider.github_effects e USING (action_id)
                LEFT JOIN executor.resource_claims c ON c.action_id=l.action_id
                WHERE e.operation=%s ORDER BY l.fence""",
                operation,
            ) == [(first, "MANUAL_REVIEW", True, "0" * 40), (second, "SUCCEEDED", None, COMMIT_SHA)]
            assert [target for _, target, _, _ in git.sends[offset:]] == [
                a.payload.target_id,
                b.payload.target_id,
            ]

    asyncio.run(scenario())
    record_property("conflicting_send_count", 0)
    record_property("quarantined_target_count", 1)


@pytest.mark.gate("P08-T08")
def test_base_drift_forces_new_revision_and_exact_approval(
    github_database, encrypted_blobs, record_property
):
    db = github_database
    git = Observed(db, FakeMode.SUCCESS)

    def set_base(value):
        with connect(db.admin) as admin:
            assert (
                admin.execute(
                    "UPDATE fake_provider.github_bases SET base_sha=%s WHERE repository_id='demo-a'",
                    (value,),
                ).rowcount
                == 1
            )

    async def scenario():
        async with publication(db, encrypted_blobs, github=git) as p:
            goal = await p.create()
            old = await p.propose(goal, approve=True)
            preview = p.preview(old)
            old_hash = preview["action_hash"]
            set_base("0" * 40)
            assert await p.executor.execute(str(old)) == "FAILED_DEFINITE"
            assert rows(db, "SELECT state,retryable FROM executor.action_ledger") == [
                ("FAILED_DEFINITE", False)
            ]
            assert rows(db, "SELECT 1 FROM fake_provider.github_effects") == []
            assert rows(db, "SELECT 1 FROM executor.resource_claims") == []
            # Only the sealed fixture source can be authorized, never a rebased patch.
            set_base(BASE_SHA)
            assert await p.executor.execute(str(old)) == "FAILED_DEFINITE"
            assert len(git.sends) == 1
            plan = await p.activities.replan(str(goal), 1)
            assert plan.revision == 2 and plan.wait_reason == "QUESTION"
            # Reaffirm the original scope separately from approving the revised effect.
            with p._api() as api:
                path = f"/api/v1/questions/{plan.question_id}"
                options = scoped(db)
                question = api.get(path, **options).json()
                options["headers"]["Idempotency-Key"] = str(uuid4())
                answer = api.post(
                    path + "/answer",
                    json={
                        "expected_version": question["version"],
                        "decision_digest": question["decision_digest"],
                        "response_kind": "choice",
                        "choice_id": "continue",
                    },
                    **options,
                )
                assert answer.status_code == 202, answer.text
            await p.ack_signal(goal)
            assert (await p.activities.refresh_goal(str(goal))).decision == "ANSWERED"
            await p.complete_tasks(goal, 2)
            fresh = await p.propose(goal)
            new = p.preview(fresh)
            assert fresh != old and new["action_hash"] != old_hash
            assert new["action"]["payload"]["base_sha"] == BASE_SHA
            assert await p.executor.execute(str(fresh)) == "DENIED"
            with p._api() as api:
                options = scoped(db)
                options["headers"]["Idempotency-Key"] = str(uuid4())
                stale = command(new)
                stale["action_hash"] = old_hash
                result = api.post(f"/api/v1/actions/{fresh}/approval", json=stale, **options)
                assert result.status_code == 409
            assert await p.executor.execute(str(fresh)) == "DENIED"
            await p.decide(fresh)
            await p.activities.refresh_goal(str(goal))
            assert await p.executor.execute(str(fresh)) == "SUCCEEDED"
            assert rows(
                db, "SELECT action_id,action_hash,commit_sha FROM fake_provider.github_effects"
            ) == [(fresh, new["action_hash"], COMMIT_SHA)]
            assert len(git.sends) == 2
            record_property("old_action_hash", old_hash)
            record_property("replanned_action_hash", new["action_hash"])

    asyncio.run(scenario())


@pytest.mark.gate("P08-T04")
def test_preexisting_foreign_branch_is_never_repointed(github_database, encrypted_blobs):
    db = github_database
    git = Observed(db, FakeMode.SUCCESS)

    async def scenario():
        async with publication(db, encrypted_blobs, github=git) as p:
            goal = await p.create()
            key = await p.propose(goal, approve=True)
            source = parse_action(p.preview(key)["action"]).payload
            other = uuid4()
            with connect(db.admin) as admin:
                admin.execute(
                    """INSERT INTO fake_provider.github_effects
                    (action_id,target_key,action_hash,fence,installation_id,repository_id,
                     operation,branch,base_branch,base_sha,commit_sha,artifact_sha256,title,
                     body,receipt_digest)
                    VALUES (%s,%s,repeat('a',64),1,'installation-a','demo-a',
                        'github.publish_branch',%s,'main',%s,repeat('b',40),repeat('c',64),'','',
                        repeat('d',64))""",
                    (other, source.target_id, source.branch, BASE_SHA),
                )
            assert await p.executor.execute(str(key)) == "FAILED_DEFINITE"
            assert await p.executor.execute(str(key)) == "FAILED_DEFINITE"
            assert len(git.sends) == 1
            assert rows(db, "SELECT action_id,commit_sha FROM fake_provider.github_effects") == [
                (other, "b" * 40)
            ]
            assert rows(
                db, "SELECT action_id,retryable,receipt_digest FROM executor.action_ledger"
            ) == [(key, False, None)]
            assert not rows(db, "SELECT 1 FROM executor.github_receipts")

    asyncio.run(scenario())
