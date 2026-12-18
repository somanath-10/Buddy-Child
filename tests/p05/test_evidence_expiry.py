"""A valid review cannot outlive its earliest required proof while locks are pending."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from conftest import connect
from p05_support import create_action
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from executor import service
from integrations.fake_provider import FakeProvider


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P05-T02")
@pytest.mark.gate("P05-T06")
def test_upstream_proof_expires_during_preflight(action_database, monkeypatch):
    db = action_database
    aid = create_action(db, approved=True)
    provider = AsyncMock(spec=FakeProvider, wraps=FakeProvider(db.provider.url()))
    load = service.load_context
    delayed = False

    async def delayed_preflight(conn, action):
        nonlocal delayed
        state = await conn.scalar(
            text("SELECT state FROM executor.action_ledger WHERE action_id=:id"), {"id": aid}
        )
        if state != "RESERVED":
            return await load(conn, action)
        # Keep the final review and both approval deadlines fresh. Only the upstream
        # evidence expires, after loading the proof chain and before the target lock.
        with connect(db.admin) as admin:
            deadline = admin.execute("""
                UPDATE tasks.task_results SET valid_until=clock_timestamp()+interval '1 second'
                WHERE task_id='inspect' RETURNING valid_until
            """).fetchone()[0]
        context = await load(conn, action)
        assert context.artifact_sha256 and context.evidence_expires_at == deadline
        await conn.execute(text("SELECT pg_sleep_until(:deadline)"), {"deadline": deadline})
        delayed = True
        return context

    monkeypatch.setattr(service, "load_context", delayed_preflight)

    async def exercise():
        engine = create_async_engine(db.executor.url(), hide_parameters=True)
        try:
            executor = service.Executor(engine, provider)
            assert await executor.execute(str(aid)) == "FAILED_DEFINITE"
            assert delayed
            assert await executor.execute(str(aid)) == "FAILED_DEFINITE"
        finally:
            await engine.dispose()

    asyncio.run(exercise())
    provider.execute.assert_not_awaited()
    with connect(db.admin) as admin:
        assert admin.execute("""
            SELECT l.state, l.retryable, t.state, t.ended_at IS NOT NULL
            FROM executor.action_ledger l JOIN executor.action_attempts t USING(action_id,fence)
        """).fetchall() == [("FAILED_DEFINITE", False, "FAILED_DEFINITE", True)]
        assert not admin.execute("SELECT 1 FROM executor.resource_claims").fetchall()
        assert not admin.execute("SELECT 1 FROM fake_provider.effects").fetchall()
