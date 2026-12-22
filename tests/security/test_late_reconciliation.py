"""A quarantined effect can be settled by a later read. It can never be sent again."""

from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from p05_support import create_action
from security.test_executor_concurrency import Counted, effects, rows, run

from executor.late import LateReconciler, recheck
from integrations.fake_provider import FakeMode, ProviderResult, ProviderState
from integrations.provider_types import ReadUnavailable

pytestmark = [pytest.mark.security, pytest.mark.integration, pytest.mark.gate("P05-T05")]


@pytest.fixture
def database(action_database):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    return action_database


class Reader(Counted):
    """Commit the effect, lose the reply, then answer reads as told."""

    def __init__(self, db, mode=FakeMode.COMMIT_THEN_TIMEOUT):
        super().__init__(db, mode)
        self.answer = None

    async def reconcile(self, *args):
        if self.answer is not None:
            self.reads.append(args)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        return await super().reconcile(*args)


def end_goal(db):
    with connect(db.admin) as conn:
        conn.execute("UPDATE goals.goals SET status='REQUIRES_REVIEW',version=version+1")


def settle_age(db):
    # The ledger guard refuses any edit of a quarantined row, so age it without triggers.
    with connect(db.admin) as conn:
        conn.execute("SET LOCAL session_replication_role=replica")
        conn.execute(
            "UPDATE executor.action_ledger SET updated_at=clock_timestamp()-interval '1 minute'"
        )


async def quarantine(service, provider, action):
    assert await service.execute(str(action)) == "UNKNOWN"
    provider.answer = ProviderResult(ProviderState.UNKNOWN)
    results = [await service.reconcile(str(action)) for _ in range(4)]
    assert results[-1] == "MANUAL_REVIEW"


def test_unreachable_reader_does_not_spend_the_read_budget(database):
    db = database
    aid = create_action(db, approved=True)
    provider = Reader(db)

    async def outage(service):
        assert await service.execute(str(aid)) == "UNKNOWN"
        for answer in (ReadUnavailable(), TimeoutError()):
            provider.answer = answer
            for _ in range(4):
                assert await service.reconcile(str(aid)) == "UNKNOWN"
        provider.answer = None
        assert await service.reconcile(str(aid)) == "SUCCEEDED"

    run(db, provider, outage)
    assert len(provider.sends) == len(effects(db)) == 1


def test_late_proof_settles_and_releases_without_a_second_send(database):
    db = database
    aid = create_action(db, approved=True)
    other = create_action(db, approved=True)
    provider = Reader(db)

    async def scenario(service):
        await quarantine(service, provider, aid)
        provider.answer = None
        # A live goal still owns its own reconciliation.
        assert await recheck(service, aid) == "NOT_ELIGIBLE"
        assert await recheck(service, uuid4()) == "NOT_ELIGIBLE"
        end_goal(db)
        for unproven in (
            ProviderResult(ProviderState.UNKNOWN),
            ProviderResult(ProviderState.SUCCEEDED, "0" * 64),
            ReadUnavailable(),
            RuntimeError("never logged"),
        ):
            provider.answer = unproven
            assert await recheck(service, aid) == "MANUAL_REVIEW"
        assert rows(db, "SELECT action_id,quarantined FROM executor.resource_claims") == [
            (aid, True)
        ]
        provider.answer = None
        settle_age(db)
        await LateReconciler(service).poll()
        assert rows(db, "SELECT state FROM executor.action_ledger WHERE action_id=%s", aid) == [
            ("SUCCEEDED",)
        ]
        assert await recheck(service, aid) == "SUCCEEDED"
        assert rows(db, "SELECT 1 FROM executor.resource_claims") == []
        # Its goal has ended, so the freed target grants the other action nothing.
        assert await service.execute(str(other)) == "DENIED"

    run(db, provider, scenario)
    assert len(provider.sends) == len(effects(db)) == 1


def test_fenced_absence_closes_without_reopening_a_send(database):
    db = database
    aid = create_action(db, approved=True)
    provider = Reader(db, FakeMode.TIMEOUT_BEFORE_EFFECT)

    async def scenario(service):
        await quarantine(service, provider, aid)
        end_goal(db)
        provider.answer = ProviderResult(ProviderState.ABSENT)
        assert await recheck(service, aid) == "FAILED_DEFINITE"
        assert await service.execute(str(aid)) == "FAILED_DEFINITE"

    run(db, provider, scenario)
    assert rows(db, "SELECT state,retryable FROM executor.action_ledger") == [
        ("FAILED_DEFINITE", False)
    ]
    assert len(provider.sends) == 1 and not effects(db)


def test_unproven_page_backs_off(database):
    db = database
    aid = create_action(db, approved=True)
    provider = Reader(db)

    async def scenario(service):
        await quarantine(service, provider, aid)
        end_goal(db)
        settle_age(db)
        late = LateReconciler(service)
        reads = len(provider.reads)
        for _ in range(3):
            await late.poll()
        assert len(provider.reads) == reads + 1

    run(db, provider, scenario)


@pytest.mark.parametrize("target", ["RESERVED", "EXECUTING", "UNKNOWN", "RECONCILING"])
def test_ledger_has_no_path_from_quarantine_back_to_work(database, target):
    db = database
    aid = create_action(db, approved=True)
    provider = Reader(db)

    async def scenario(service):
        await quarantine(service, provider, aid)

    run(db, provider, scenario)
    for change in ("state=%s", "state='FAILED_DEFINITE',retryable=(%s::text IS NOT NULL)"):
        with (
            pytest.raises(psycopg.errors.CheckViolation),
            connect(db.admin) as conn,
        ):
            conn.execute(f"UPDATE executor.action_ledger SET {change}", (target,))
    assert isinstance(aid, UUID)
