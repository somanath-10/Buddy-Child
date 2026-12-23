"""Real DB roles and a separate fake effect transaction, never an external service."""

import asyncio
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from conftest import connect
from p05_support import create_action, decide
from sqlalchemy.ext.asyncio import create_async_engine

from executor import ledger
from executor.service import Executor
from executor.worker import Activities
from integrations.fake_provider import FakeMode, FakeProvider, ProviderResult, ProviderState

pytestmark = [pytest.mark.security, pytest.mark.integration]


class Counted(FakeProvider):
    def __init__(self, db, mode=FakeMode.SUCCESS):
        super().__init__(db.provider.url(), mode)
        self.sends = []
        self.reads = []

    async def execute(self, *args):
        self.sends.append(args)
        return await super().execute(*args)

    async def reconcile(self, *args):
        self.reads.append(args)
        return await super().reconcile(*args)


def run(db, provider, scenario, *, role=None):
    async def exercise():
        engine = create_async_engine((role or db.executor).url(), hide_parameters=True)
        try:
            return await scenario(Executor(engine, provider))
        finally:
            await engine.dispose()

    return asyncio.run(exercise())


def rows(db, statement, *params):
    with connect(db.admin) as conn:
        return conn.execute(statement, params).fetchall()


def expire_lease(db, action):
    with connect(db.admin) as conn:
        assert (
            conn.execute(
                """UPDATE executor.action_ledger SET updated_at=clock_timestamp()-interval '1 minute'
               WHERE action_id=%s""",
                (action,),
            ).rowcount
            == 1
        )


def effects(db):
    return rows(
        db, "SELECT action_id, target_key, action_hash, receipt_digest FROM fake_provider.effects"
    )


@pytest.mark.gate("P05-T04")
@pytest.mark.gate("P05-T09")
def test_ten_claims_one_send_one_immutable_receipt(action_database, record_property):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db)

    async def concurrent(service):
        results = await asyncio.gather(*(service.execute(str(aid)) for _ in range(10)))
        assert set(results) <= {"RESERVED", "EXECUTING", "SUCCEEDED"}
        assert "SUCCEEDED" in results
        assert await service.execute(str(aid)) == "SUCCEEDED"

    run(db, provider, concurrent)
    assert len(provider.sends) == 1
    action, target, digest, fence = provider.sends[0]
    assert action == aid and target == "demo-a" and fence > 0
    exact = sha256(f"fake_publish:v1\0{aid}\0{target}\0{digest}".encode()).hexdigest()
    assert effects(db) == [(aid, target, digest, exact)]
    assert rows(
        db,
        """
        SELECT l.state, l.fence, l.receipt_digest, l.action_hash, l.external_ref, a.state
        FROM executor.action_ledger l JOIN executor.action_attempts a USING(action_id,fence)
        """,
    ) == [("SUCCEEDED", fence, exact, digest, f"fake_publish:{aid}", "SUCCEEDED")]
    assert rows(db, "SELECT 1 FROM executor.resource_claims") == []
    with pytest.raises(psycopg.errors.CheckViolation), connect(db.executor) as conn:
        conn.execute("UPDATE executor.action_ledger SET receipt_digest=repeat('0',64)")
    assert rows(db, "SELECT receipt_digest FROM executor.action_ledger") == [(exact,)]
    record_property("concurrent_requests", 10)
    record_property("sends", len(provider.sends))


@pytest.mark.gate("P05-T05")
def test_lost_ack_read_exact_marker_after_kill_switch(action_database):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db, FakeMode.COMMIT_THEN_TIMEOUT)

    async def lost(service):
        assert await service.execute(str(aid)) == "UNKNOWN"
        assert len(effects(db)) == 1
        assert rows(db, "SELECT state,receipt_digest FROM executor.action_ledger") == [
            ("UNKNOWN", None)
        ]
        with connect(db.admin) as conn:
            conn.execute("UPDATE policy.settings SET kill_switch=true")
        assert await service.execute(str(aid)) == "UNKNOWN"
        results = await asyncio.gather(*(service.reconcile(str(aid)) for _ in range(5)))
        assert set(results) <= {"RECONCILING", "SUCCEEDED"}
        assert "SUCCEEDED" in results
        assert await service.reconcile(str(aid)) == "SUCCEEDED"

    run(db, provider, lost)
    assert len(provider.sends) == len(provider.reads) == len(effects(db)) == 1
    assert provider.sends == provider.reads
    assert rows(db, "SELECT state,receipt_digest FROM executor.action_ledger") == [
        ("SUCCEEDED", effects(db)[0][3])
    ]


@pytest.mark.gate("P05-T06")
@pytest.mark.gate("P05-T10")
@pytest.mark.chaos
@pytest.mark.parametrize("after_commit", [False, True])
def test_crash_then_stale_fence_and_no_redispatch(action_database, after_commit):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db)

    async def crash(service):
        claim = await service._claim(aid, read_only=False)
        assert isinstance(claim, ledger.Claim)
        if after_commit:
            assert await service._begin_send(claim) == "EXECUTING"
            # Commit a separate fixture write and lose the caller before it can persist evidence.
            await provider.execute(aid, claim.resource_key, claim.action_hash, claim.fence)
        assert await service.execute(str(aid)) == ("EXECUTING" if after_commit else "RESERVED")
        expire_lease(db, aid)
        # A send follows only the committed EXECUTING CAS, so a stale RESERVED row is
        # proof of no effect: a definite failure, never a review and never a resend.
        assert await service.execute(str(aid)) == ("UNKNOWN" if after_commit else "FAILED_DEFINITE")
        async with service.engine.begin() as conn:
            assert not await ledger.move(conn, claim, "EXECUTING", "SUCCEEDED")
            assert not await ledger.move(conn, claim, "RESERVED", "EXECUTING")
        if after_commit:
            assert await service.reconcile(str(aid)) == "SUCCEEDED"
        else:
            # The expired worker cannot resume its send.
            assert await service._begin_send(claim) == "FAILED_DEFINITE"
            assert await service.reconcile(str(aid)) == "FAILED_DEFINITE"
            assert await service.execute(str(aid)) == "FAILED_DEFINITE"
            assert rows(db, "SELECT state, retryable FROM executor.action_ledger") == [
                ("FAILED_DEFINITE", True)
            ]
            assert rows(db, "SELECT state FROM executor.action_attempts") == [("FAILED_DEFINITE",)]
            # The target is free again; only a fresh approval may try once more.
            assert not rows(db, "SELECT 1 FROM executor.resource_claims WHERE quarantined")

    run(db, provider, crash)
    assert len(provider.sends) == len(effects(db)) == int(after_commit)
    assert not provider.reads or after_commit
    if not after_commit:
        decide(db, aid)
        retry = Counted(db)
        assert run(db, retry, lambda service: service.execute(str(aid))) == "SUCCEEDED"
        assert len(retry.sends) == len(effects(db)) == 1


@pytest.mark.gate("P05-T06")
@pytest.mark.gate("P05-T04")
@pytest.mark.parametrize("mode", [FakeMode.DEFINITE_FAILURE, FakeMode.TIMEOUT_BEFORE_EFFECT])
def test_only_fresh_approval_after_no_effect_allows_retry(action_database, mode):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db, mode)

    async def fail(service):
        state = await service.execute(str(aid))
        if mode == FakeMode.TIMEOUT_BEFORE_EFFECT:
            assert state == "UNKNOWN"
            state = await service.reconcile(str(aid))
        assert state == "FAILED_DEFINITE"
        assert await service.execute(str(aid)) == "FAILED_DEFINITE"

    run(db, provider, fail)
    assert len(provider.sends) == 1 and not effects(db)
    new_approval = decide(db, aid)
    retry = Counted(db)
    assert run(db, retry, lambda service: service.execute(str(aid))) == "SUCCEEDED"
    assert len(retry.sends) == len(effects(db)) == 1
    assert provider.sends[0][:3] == retry.sends[0][:3]
    assert provider.sends[0][-1] < retry.sends[0][-1]
    assert rows(
        db,
        """SELECT state,approval_id=%s FROM executor.action_attempts
            ORDER BY attempt_no""",
        new_approval,
    ) == [("FAILED_DEFINITE", False), ("SUCCEEDED", True)]


@pytest.mark.gate("P05-T11")
@pytest.mark.gate("P05-T05")
def test_two_goals_share_target_block_until_exact_read_independent_still_works(action_database):
    db = action_database
    a, b = [create_action(db, approved=True) for _ in range(2)]
    c = create_action(db, owner="b", approved=True)
    first_committed, release_reply = asyncio.Event(), asyncio.Event()

    class LostAck(Counted):
        async def execute(self, *args):
            result = await super().execute(*args)
            if args[0] == a:
                first_committed.set()
                await release_reply.wait()
                return ProviderResult(ProviderState.UNKNOWN)
            return result

    provider = LostAck(db)

    async def race(service):
        pending = asyncio.create_task(service.execute(str(a)))
        try:
            await asyncio.wait_for(first_committed.wait(), timeout=4)
            # Both must return *before* the first caller gets its reply. No
            # operational DB transaction or approval lock is held at this point.
            with connect(db.admin) as conn:
                conn.execute("SET LOCAL lock_timeout='500ms'")
                conn.execute("SELECT * FROM policy.approvals FOR UPDATE")
                conn.execute("SELECT * FROM goals.goals FOR UPDATE")
            assert await asyncio.wait_for(service.execute(str(b)), timeout=2) == "BUSY"
            assert await asyncio.wait_for(service.execute(str(c)), timeout=2) == "SUCCEEDED"
        finally:
            release_reply.set()
        assert await pending == "UNKNOWN"
        assert await service.execute(str(b)) == "BUSY"
        assert [args[0] for args in provider.sends] == [a, c]
        assert rows(db, "SELECT action_id,quarantined FROM executor.resource_claims") == [(a, True)]
        assert await service.reconcile(str(a)) == "SUCCEEDED"
        assert await service.execute(str(b)) == "SUCCEEDED"
        assert provider.sends[-1][-1] > provider.sends[0][-1]

    run(db, provider, race)
    assert len(provider.sends) == len(effects(db)) == 3
    assert {row[0] for row in effects(db)} == {a, b, c}


@pytest.mark.gate("P05-T07")
def test_direct_non_temporal_wrong_run_and_wrong_role_denied(action_database):
    from temporalio.testing import ActivityEnvironment

    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db)

    async def reject(service):
        worker = Activities(service)
        assert await worker.execute_action(str(aid)) == "DENIED"
        assert await service.execute({"action_id": str(aid), "target_id": "demo-b"}) == "DENIED"
        assert await service.execute("internal.read") == "DENIED"
        unknown_run = ActivityEnvironment()
        goal_id = rows(db, "SELECT goal_id FROM policy.action_proposals")[0][0]
        unknown_run.info = replace(
            unknown_run.info,
            workflow_type="GoalWorkflow",
            workflow_id=f"goal:{goal_id}",
            workflow_run_id=str(uuid4()),
        )
        assert await unknown_run.run(worker.execute_action, str(aid)) == "DENIED"

    run(db, provider, reject)
    for role in (db.gateway, db.worker, db.provider):
        assert run(db, provider, lambda s: s.execute(str(aid)), role=role) == "DENIED"
    assert not provider.sends and not effects(db)


@pytest.mark.gate("P05-T01")
@pytest.mark.gate("P05-T03")
@pytest.mark.gate("P05-T12")
@pytest.mark.parametrize("stop", ["kill", "policy", "revoke", "cancel", "expired"])
def test_second_authority_check_and_stale_token(action_database, stop):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db)

    async def stop_before_send(service):
        claim = await service._claim(aid, read_only=False)
        assert isinstance(claim, ledger.Claim)
        async with service.engine.begin() as conn:
            for changed in (
                replace(claim, claim_token=uuid4()),
                replace(claim, fence=claim.fence + 1),
                replace(claim, action_hash="0" * 64),
            ):
                assert not await ledger.move(conn, changed, "RESERVED", "EXECUTING")
        if stop == "revoke":
            await asyncio.to_thread(decide, db, aid, "revoke")
        else:
            changes = {
                "kill": "UPDATE policy.settings SET kill_switch=true",
                "policy": "UPDATE policy.settings SET policy_version=policy_version+1",
                "cancel": "UPDATE goals.goals SET status='CANCEL_REQUESTED',version=version+1",
                "expired": "UPDATE policy.approvals SET expires_at=clock_timestamp()-interval '1 second'",
            }
            with connect(db.admin) as conn:
                conn.execute(changes[stop])
        assert await service._begin_send(claim) == "FAILED_DEFINITE"
        assert await service.execute(str(aid)) == "FAILED_DEFINITE"

    run(db, provider, stop_before_send)
    assert not provider.sends and not effects(db)
    assert rows(db, "SELECT state,retryable FROM executor.action_ledger") == [
        ("FAILED_DEFINITE", False)
    ]
    assert not rows(db, "SELECT 1 FROM executor.resource_claims")


@pytest.mark.gate("P05-T09")
@pytest.mark.gate("P05-T03")
def test_corrupt_canonical_data_and_ledger_link_refused(action_database):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db)

    # Only the disposable administrator can simulate corruption in the stored bytes.
    with connect(db.admin) as conn:
        conn.execute("""UPDATE policy.action_proposals
            SET canonical_json=replace(canonical_json,'demo-a','demo-b')""")
    assert run(db, provider, lambda s: s.execute(str(aid))) == "DENIED"
    assert not provider.sends and not effects(db)

    with connect(db.admin) as conn:
        conn.execute("""UPDATE policy.action_proposals
            SET canonical_json=replace(canonical_json,'demo-b','demo-a')""")

    async def verify_link(service):
        claim = await service._claim(aid, read_only=False)
        assert isinstance(claim, ledger.Claim)
        async with service.engine.begin() as conn:
            mismatch = await ledger.locked(conn, aid, "0" * 64, claim.resource_key)
            assert mismatch.state == "DENIED"
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connect(db.executor) as conn:
            conn.execute("UPDATE executor.action_ledger SET action_hash=repeat('0',64)")
        assert await service._begin_send(replace(claim, action_hash="0" * 64)) == "UNKNOWN"

    run(db, provider, verify_link)
    assert not provider.sends and not effects(db)


@pytest.mark.gate("P05-T10")
@pytest.mark.gate("P05-T09")
def test_contradictory_receipt_and_missing_marker_after_cancel_quarantine(action_database):
    db = action_database
    aid = create_action(db, approved=True)
    other = create_action(db, approved=True)

    class WrongReceipt(Counted):
        async def execute(self, *args):
            self.sends.append(args)
            return ProviderResult(ProviderState.SUCCEEDED, "0" * 64)

    provider = WrongReceipt(db)

    async def unresolved(service):
        assert await service.execute(str(aid)) == "UNKNOWN"
        with connect(db.admin) as conn:
            conn.execute(
                """UPDATE goals.goals SET status='CANCEL_REQUESTED',version=version+1
                WHERE id=(SELECT goal_id FROM policy.action_proposals WHERE id=%s)""",
                (aid,),
            )
            conn.execute("UPDATE policy.settings SET kill_switch=true")
        assert await service.reconcile(str(aid)) == "UNKNOWN"
        assert await service.reconcile(str(aid)) == "MANUAL_REVIEW"
        assert await service.reconcile(str(aid)) == "MANUAL_REVIEW"
        with connect(db.admin) as conn:
            conn.execute("UPDATE policy.settings SET kill_switch=false")
        assert await service.execute(str(aid)) == "MANUAL_REVIEW"
        assert await service.execute(str(other)) == "DENIED"  # old policy version
        fresh = await asyncio.to_thread(create_action, db, approved=True)
        assert await service.execute(str(fresh)) == "BUSY"  # still quarantined

    run(db, provider, unresolved)
    assert len(provider.sends) == 1 and len(provider.reads) == 2 and not effects(db)
    assert rows(db, "SELECT state,receipt_digest FROM executor.action_ledger") == [
        ("MANUAL_REVIEW", None)
    ]
    assert rows(db, "SELECT action_id,quarantined FROM executor.resource_claims") == [(aid, True)]


@pytest.mark.gate("P05-T06")
@pytest.mark.chaos
def test_crashed_reader_loses_token_without_changing_attempt_fence(action_database):
    db = action_database
    aid = create_action(db, approved=True)
    provider = Counted(db, FakeMode.COMMIT_THEN_TIMEOUT)

    async def recover(service):
        assert await service.execute(str(aid)) == "UNKNOWN"
        first = await service._claim(aid, read_only=True)
        assert isinstance(first, ledger.Claim)
        assert await service.reconcile(str(aid)) == "RECONCILING"
        expire_lease(db, aid)
        second = await service._claim(aid, read_only=True)
        assert isinstance(second, ledger.Claim)
        assert second.fence == first.fence and second.claim_token != first.claim_token
        async with service.engine.begin() as conn:
            assert not await ledger.move(conn, first, "RECONCILING", "SUCCEEDED")
        from executor.reconcile import observe

        assert await observe(service.engine, provider, second, read_only=True) == "SUCCEEDED"

    run(db, provider, recover)
    assert len(provider.sends) == len(effects(db)) == 1
    assert rows(db, "SELECT state,reconcile_count FROM executor.action_ledger") == [
        ("SUCCEEDED", 2)
    ]
