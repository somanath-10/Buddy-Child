"""Sealed provider cases. Policy/approval and executor integration use separate fixtures."""

import ast
import asyncio
import secrets
from hashlib import sha256
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import ROOT, connect
from sqlalchemy import URL

from buddy.policy.canonical import action_hash, expected_receipt
from buddy.policy.engine import github_action
from common.runtime_fixture import PATCH_BYTES, PATCH_DIGEST
from integrations.github import read_adapter
from integrations.github.objects import BASE_SHA, COMMIT_SHA, SOURCE_SHA256, build_commit
from integrations.github.reconcile import GitReadback, external_ref, receipt_digest
from integrations.github.write_adapter import GitFault, GitWriteAdapter
from integrations.local_store import LocalStore
from integrations.provider_types import FakeMode, ProviderResult, ProviderState

pytestmark = pytest.mark.security


def _pair(project=None):
    binding = dict(project_id=project or uuid4(), actor_id=uuid4(), goal_id=uuid4(), revision=1)
    return (
        github_action(**binding, operation="github.publish_branch"),
        github_action(**binding, operation="github.create_pull_request"),
    )


def _marker(action, fence=1):
    return action, action.payload.target_id, action_hash(action), fence


def _count(db):
    with connect(db.admin) as conn:
        return conn.execute("SELECT count(*) FROM fake_provider.github_effects").fetchone()[0]


@pytest.mark.unit
@pytest.mark.gate("P08-T02")
@pytest.mark.gate("P08-T05")
def test_p08_sealed_git_object_graph(monkeypatch, record_property):
    obj = build_commit(SOURCE_SHA256, PATCH_BYTES)
    assert obj.source_sha256 == read_adapter.COMMIT_SHA
    assert obj.artifact_sha256 == PATCH_DIGEST == sha256(PATCH_BYTES).hexdigest()
    assert obj.base_sha == BASE_SHA == "df57df3cd64ab46a1a3507ad0b58cf18271a6944"
    assert obj.commit_sha == COMMIT_SHA == "300ff5b01625425a54e0c2bc7d1571aa7ba884b2"
    assert BASE_SHA != SOURCE_SHA256[:40]
    for pin, patch in (
        (BASE_SHA, PATCH_BYTES),
        ("a" * 64, PATCH_BYTES),
        (SOURCE_SHA256, PATCH_BYTES[:-1]),
        (SOURCE_SHA256, PATCH_BYTES.replace(b"calc.py", b"demo.py")),
        (SOURCE_SHA256, bytearray(PATCH_BYTES)),
    ):
        with pytest.raises(ValueError):
            build_commit(pin, patch)
    monkeypatch.setattr(read_adapter, "_entry", lambda _: (200, "100644", b"changed source"))
    with pytest.raises(read_adapter.SourceDenied):
        build_commit(SOURCE_SHA256, PATCH_BYTES)
    record_property("source_sha256", SOURCE_SHA256)
    record_property("provider_base_sha1", BASE_SHA)
    record_property("provider_child_sha1", COMMIT_SHA)
    record_property("verified_patch_sha256", PATCH_DIGEST)


@pytest.mark.unit
@pytest.mark.gate("P08-T01")
@pytest.mark.gate("P08-T10")
def test_p08_import_and_environment_boundaries(monkeypatch):
    src = ROOT / "src"
    for path in src.rglob("*.py"):
        if path.is_relative_to(src / "executor"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                assert not any(n.name == "integrations.github.write_adapter" for n in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "integrations.github.write_adapter"
                assert not any(n.name == "write_adapter" for n in node.names)
    secret = secrets.token_hex(32)
    for k, v in {
        "BUDDY_ENV": "test",
        "BUDDY_DB_HOST": "127.0.0.1",
        "BUDDY_DB_NAME": "buddy_dev",
        "BUDDY_DB_USER": "buddy_executor_service",
        "BUDDY_DB_PASSWORD": secrets.token_hex(32),
        "BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD": secret,
        "BUDDY_ENABLE_FAKE_EXECUTOR": "1",
        "BUDDY_ENABLE_FAKE_GITHUB": "1",
        "BUDDY_PROTECTED_WRITES": "false",
        "BUDDY_FAKE_ADAPTERS": "true",
    }.items():
        monkeypatch.setenv(k, v)
    adapter = GitWriteAdapter.from_env()
    assert secret not in repr(adapter)
    assert not any(
        hasattr(adapter, n)
        for n in ("merge", "force_push", "delete", "create_issue", "update_issue", "deploy")
    )
    for key, val in (
        ("BUDDY_DB_USER", "buddy_workflow_worker"),
        ("BUDDY_PROTECTED_WRITES", "true"),
        ("BUDDY_ENV", "pilot"),
        ("BUDDY_ENABLE_FAKE_EXECUTOR", "0"),
        ("BUDDY_DB_PASSWORD", secret),
        ("BUDDY_ENABLE_FAKE_GITHUB", "0"),
        ("BUDDY_FAKE_ADAPTERS", "false"),
    ):
        with monkeypatch.context() as ctx:
            ctx.setenv(key, val)
            with pytest.raises(RuntimeError, match="GIT_FIXTURE_DISABLED"):
                GitWriteAdapter.from_env()
    with pytest.raises(RuntimeError, match="GIT_FIXTURE_DISABLED"):
        GitReadback.from_env()
    monkeypatch.setenv("BUDDY_DB_USER", "buddy_workflow_worker")
    monkeypatch.setenv("BUDDY_LOCAL_FAKE_READER_PASSWORD", secrets.token_hex(32))
    assert not hasattr(GitReadback.from_env(), "execute")


@pytest.mark.unit
@pytest.mark.gate("P08-T01")
@pytest.mark.gate("P08-T10")
def test_p08_wrong_bindings_never_open_provider(monkeypatch):
    def no_call(_):
        raise AssertionError("invalid request reached provider")

    monkeypatch.setattr(LocalStore, "connect", no_call)
    url = URL.create(
        "postgresql",
        username="buddy_fake_provider",
        password=secrets.token_hex(32),
        host="127.0.0.1",
        database="buddy_dev",
    )
    for bad in (
        url.set(username="buddy_fake_reader"),
        url.set(host="outside.invalid"),
        url.set(database="production"),
        url.set(query={"host": "outside.invalid"}),
    ):
        with pytest.raises(ValueError):
            GitWriteAdapter(bad)
    adapter = GitWriteAdapter(url)
    branch, pull = _pair()
    bad = []
    for act, update in (
        (branch, {"installation_id": "installation-b"}),
        (branch, {"repository_id": "demo-b"}),
        (branch, {"branch": "main"}),
        (branch, {"base_sha": "a" * 40}),
        (branch, {"branch": f"buddy/{uuid4().hex}/r1"}),
        (branch, {"commit_sha": "a" * 40}),
        (branch, {"artifact_sha256": "1" * 64}),
        (branch, {"operation": "github.create_issue"}),
        (pull, {"title": "Altered"}),
        (pull, {"body": "Untrusted text"}),
        (pull, {"head_sha": "f" * 40}),
    ):
        payload = act.payload.model_copy(update=update)
        changed = act.model_copy(update={"payload": payload})
        try:
            digest = action_hash(changed)
        except ValueError:
            digest = action_hash(act)
        bad.append((changed, payload.target_id, digest, 1))
    bad.extend([(branch, branch.payload.target_id, "f" * 64, 1), _marker(branch, True)])
    for marker in bad:
        assert asyncio.run(adapter.execute(*marker)).state is ProviderState.DEFINITE_FAILURE
        assert asyncio.run(adapter.reconcile(*marker)).state is ProviderState.AMBIGUOUS


@pytest.mark.integration
@pytest.mark.gate("P08-T01")
def test_p08_read_only_verifier_and_executor_only_inserts(github_database):
    db = github_database
    for settings in (db.gateway, db.executor, db.worker, db.relay, db.github_reader, db.provider):
        with connect(settings, autocommit=True) as conn:
            forbidden = [
                "UPDATE fake_provider.github_bases SET base_sha=base_sha",
                "DELETE FROM fake_provider.github_effects",
            ]
            if settings != db.provider:
                forbidden.append("INSERT INTO fake_provider.github_effects DEFAULT VALUES")
            if settings not in (db.provider, db.github_reader):
                forbidden.append("SELECT * FROM fake_provider.github_effects")
            for query in forbidden:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(query)
    with pytest.raises(ValueError):
        GitReadback(db.provider.url())
    with pytest.raises(ValueError):
        GitWriteAdapter(db.github_reader.url())
    asyncio.run(GitReadback(db.github_reader.url()).check())
    asyncio.run(GitWriteAdapter(db.provider.url()).check())
    assert _count(db) == 0


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P08-T02")
@pytest.mark.gate("P08-T03")
def test_p08_exact_readback_after_lost_acks_and_concurrent_duplicates(
    github_database, record_property
):
    db = github_database
    writer = GitWriteAdapter(db.provider.url())
    lost = GitWriteAdapter(db.provider.url(), FakeMode.COMMIT_THEN_TIMEOUT)
    reader = GitReadback(db.github_reader.url())
    branch, pull = _pair(db.project_a)

    async def run():
        assert (await writer.execute(*_marker(pull, 2))).state is ProviderState.DEFINITE_FAILURE
        assert _count(db) == 0
        for fence, action in enumerate((branch, pull), 1):
            marker = _marker(action, fence)
            assert (await reader.reconcile(*marker)).state is ProviderState.UNKNOWN
            assert (await lost.execute(*marker)).state is ProviderState.UNKNOWN
            digest = receipt_digest(
                UUID(action.action_id), action.payload.target_id, action_hash(action)
            )
            assert digest == expected_receipt(action)
            assert (
                external_ref(UUID(action.action_id), COMMIT_SHA)
                == f"github:{action.action_id}:{COMMIT_SHA}"
            )
            # This tests provider idempotence under duplicate delivery, not an Executor resend.
            replies = await asyncio.gather(
                reader.reconcile(*marker),
                writer.reconcile(*marker),
                writer.execute(*marker),
                writer.execute(*marker),
            )
            assert replies == [ProviderResult(ProviderState.SUCCEEDED, digest)] * 4
            assert (
                await reader.reconcile(*_marker(action, fence + 1))
            ).state is ProviderState.AMBIGUOUS
            assert _count(db) == fence

    asyncio.run(run())
    with connect(db.admin) as conn:
        assert conn.execute("""
          SELECT operation,base_sha,commit_sha,artifact_sha256,title,body
          FROM fake_provider.github_effects ORDER BY fence""").fetchall() == [
            ("github.publish_branch", BASE_SHA, COMMIT_SHA, PATCH_DIGEST, "", ""),
            (
                "github.create_pull_request",
                BASE_SHA,
                COMMIT_SHA,
                "",
                pull.payload.title,
                pull.payload.body,
            ),
        ]
    record_property("lost_acknowledgements", 2)
    record_property("logical_effects", 2)


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P08-T04")
@pytest.mark.gate("P08-T05")
@pytest.mark.gate("P08-T08")
def test_p08_base_or_head_drift_and_ambiguous_pr(github_database):
    db = github_database
    writer = GitWriteAdapter(db.provider.url())
    reader = GitReadback(db.github_reader.url())
    branch, pull = _pair(db.project_a)

    def move_base(sha):
        with connect(db.admin) as conn:
            conn.execute("UPDATE fake_provider.github_bases SET base_sha=%s", (sha,))

    def move_head(sha):
        with connect(db.admin) as conn:
            conn.execute(
                "UPDATE fake_provider.github_effects SET commit_sha=%s WHERE operation='github.publish_branch'",
                (sha,),
            )

    async def run():
        assert await reader.current_base("installation-a", "demo-a") == BASE_SHA
        assert await reader.current_base("installation-a", "demo-b") is None
        move_base("a" * 40)
        assert (await writer.execute(*_marker(branch))).state is ProviderState.DEFINITE_FAILURE
        assert _count(db) == 0
        move_base(BASE_SHA)
        assert (await writer.execute(*_marker(branch))).state is ProviderState.SUCCEEDED
        move_head("f" * 40)
        assert (await writer.execute(*_marker(branch))).state is ProviderState.AMBIGUOUS
        assert (await writer.execute(*_marker(pull, 2))).state is ProviderState.DEFINITE_FAILURE
        assert _count(db) == 1
        move_head(COMMIT_SHA)
        move_base("a" * 40)
        assert (await reader.reconcile(*_marker(branch))).state is ProviderState.AMBIGUOUS
        assert (await writer.execute(*_marker(pull, 2))).state is ProviderState.DEFINITE_FAILURE
        assert _count(db) == 1
        move_base(BASE_SHA)
        assert (await writer.execute(*_marker(pull, 2))).state is ProviderState.SUCCEEDED
        with connect(db.admin) as conn:
            conn.execute(
                "UPDATE fake_provider.github_effects SET title='Drift' WHERE operation='github.create_pull_request'"
            )
        assert (await reader.reconcile(*_marker(pull, 2))).state is ProviderState.AMBIGUOUS
        assert (await writer.execute(*_marker(pull, 2))).state is ProviderState.AMBIGUOUS
        assert _count(db) == 2

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P08-T07")
@pytest.mark.gate("P08-T11")
def test_p08_same_target_cannot_be_taken_over_and_missing_is_not_proof(github_database):
    db = github_database
    url = db.provider.url()
    branch, _ = _pair(db.project_a)
    second, _ = _pair(db.project_a)
    writer = GitWriteAdapter(url)
    reader = GitReadback(db.github_reader.url())
    marker = _marker(branch)

    async def run():
        for mode in (GitFault.AUTHORIZATION_REVOKED, GitFault.RATE_LIMITED):
            assert (
                await GitWriteAdapter(url, mode).execute(*marker)
            ).state is ProviderState.DEFINITE_FAILURE
        before = GitWriteAdapter(url, FakeMode.TIMEOUT_BEFORE_EFFECT)
        assert (await before.execute(*marker)).state is ProviderState.UNKNOWN
        assert (await reader.reconcile(*marker)).state is ProviderState.UNKNOWN
        assert _count(db) == 0
        lost = GitWriteAdapter(url, FakeMode.COMMIT_THEN_TIMEOUT)
        assert (await lost.execute(*marker)).state is ProviderState.UNKNOWN
        blocked = (second, branch.payload.target_id, action_hash(second), 2)
        assert (await writer.execute(*blocked)).state is ProviderState.DEFINITE_FAILURE
        assert _count(db) == 1
        assert (await reader.reconcile(*marker)).state is ProviderState.SUCCEEDED
        assert (await writer.execute(*_marker(second, 2))).state is ProviderState.SUCCEEDED
        assert _count(db) == 2

    asyncio.run(run())
