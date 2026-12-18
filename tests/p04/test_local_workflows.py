import pytest

from buddy.workflows.local import local_process


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.parametrize("role", ["buddy_workflow_worker", "buddy_workflow_relay"])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("BUDDY_DB_HOST", "remote.invalid"),
        ("BUDDY_DB_USER", "buddy_gateway"),
        ("BUDDY_TEMPORAL_ADDRESS", "remote.invalid:7233"),
        ("BUDDY_TEMPORAL_ADDRESS", "127.0.0.1:99999"),
        ("BUDDY_TEMPORAL_TASK_QUEUE", ""),
    ],
)
def test_only_local_role_specific_workflows(monkeypatch, role, key, value):
    monkeypatch.setenv("BUDDY_DB_USER", role)
    monkeypatch.setenv("BUDDY_DB_HOST", "db")
    monkeypatch.setenv("BUDDY_TEMPORAL_ADDRESS", "temporal:7233")
    monkeypatch.setenv("BUDDY_TEMPORAL_TASK_QUEUE", "test-queue")
    db, address, queue = local_process(role)
    assert db.user == role and address == "temporal:7233" and queue == "test-queue"
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="INVALID_LOCAL_WORKFLOW_CONFIGURATION"):
        local_process(role)
