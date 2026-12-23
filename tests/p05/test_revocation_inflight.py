"""Revoking authority after dispatch cannot cancel an in-flight effect."""

import asyncio
from hashlib import sha256

import pytest
from conftest import connect
from fastapi.testclient import TestClient
from p05_support import create_action, decide, scoped
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from executor.service import Executor
from integrations.fake_provider import FakeProvider


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P05-T03")
@pytest.mark.gate("P05-T09")
def test_revoke_after_dispatch_preserves_exact_receipt(action_database):
    db = action_database
    aid = create_action(db, approved=True)
    entered, release = asyncio.Event(), asyncio.Event()

    class PausedProvider(FakeProvider):
        sends = 0

        async def execute(self, *args):
            self.sends += 1
            entered.set()
            await release.wait()
            return await super().execute(*args)

    provider = PausedProvider(db.provider.url())

    async def race():
        engine = create_async_engine(db.executor.url(), hide_parameters=True)
        service = Executor(engine, provider)
        try:
            async with asyncio.TaskGroup() as group:
                pending = group.create_task(service.execute(str(aid)))
                await asyncio.wait_for(entered.wait(), timeout=4)
                # The dispatch decision must already be visible to a separate session.
                with connect(db.admin) as conn:
                    assert conn.execute(
                        "SELECT state FROM executor.action_ledger WHERE action_id=%s", (aid,)
                    ).fetchall() == [("EXECUTING",)]
                revoked = await asyncio.to_thread(decide, db, aid, "revoke", full=True)
                # Accepted, and honest that the send had already started (O-W9).
                assert revoked["state"] == "REVOKED"
                assert revoked["effect_state"] == "EXECUTING"
                assert await service.execute(str(aid)) == "EXECUTING"
                release.set()
            assert pending.result() == "SUCCEEDED"
            assert await service.reconcile(str(aid)) == "SUCCEEDED"
            assert await service.execute(str(aid)) == "SUCCEEDED"
        finally:
            await engine.dispose()

    asyncio.run(race())
    assert provider.sends == 1
    path = f"/api/v1/actions/{aid}"
    with TestClient(create_app(db.settings, db.gateway)) as client:
        proposal = client.get(path, **scoped(db))
        receipt = client.get(f"{path}/receipt", **scoped(db))
    assert proposal.status_code == receipt.status_code == 200
    assert proposal.json()["state"] == "REVOKED"
    digest = proposal.json()["action_hash"]
    exact = sha256(f"fake_publish:v1\0{aid}\0demo-a\0{digest}".encode()).hexdigest()
    assert receipt.json()["state"] == "SUCCEEDED"
    assert receipt.json()["receipt_digest"] == exact
    assert receipt.json()["attempt_no"] == 1
    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT action_id,action_hash,receipt_digest FROM fake_provider.effects"
        ).fetchall() == [(aid, digest, exact)]
