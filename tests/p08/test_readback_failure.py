"""An unexpected read-back failure proves nothing and is visible, without its text."""

import asyncio
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest

from buddy.verification import github
from buddy.verification.github import PublicationChecks, _Receipt

pytestmark = [pytest.mark.unit, pytest.mark.security]


@pytest.mark.gate("P08-T05")
def test_unexpected_readback_error_is_unverified_and_logged_by_type(monkeypatch, caplog):
    secret = "postgresql://reader:" + uuid4().hex + "@db/buddy"

    class Broken:
        async def reconcile(self, *_args):
            raise KeyError(secret)

    monkeypatch.setattr(github, "action_hash", lambda _action: "a" * 64)
    action = SimpleNamespace(payload=SimpleNamespace(target_id="fixture:target"))
    receipt = _Receipt(action, uuid4(), 1, "b" * 64)
    checks = PublicationChecks(uuid4(), uuid4(), uuid4(), "c" * 64, (receipt,))
    caplog.set_level(logging.WARNING)
    assert asyncio.run(checks.verify(Broken())) is False
    assert "github_readback_failed error=KeyError" in caplog.text
    assert secret not in caplog.text


@pytest.mark.gate("P08-T05")
def test_unavailable_readback_is_still_raised(monkeypatch, caplog):
    from integrations.provider_types import ReadUnavailable

    class Down:
        async def reconcile(self, *_args):
            raise ReadUnavailable

    monkeypatch.setattr(github, "action_hash", lambda _action: "a" * 64)
    action = SimpleNamespace(payload=SimpleNamespace(target_id="fixture:target"))
    receipt = _Receipt(action, uuid4(), 1, "b" * 64)
    checks = PublicationChecks(uuid4(), uuid4(), uuid4(), "c" * 64, (receipt,))
    with pytest.raises(ReadUnavailable):
        asyncio.run(checks.verify(Down()))
    assert "github_readback_failed" not in caplog.text
