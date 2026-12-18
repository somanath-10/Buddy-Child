"""Coordinated synthetic recovery: named WAL cut, Temporal, artifacts and learner."""

import asyncio
from hashlib import sha256
from os import urandom
from time import monotonic
from uuid import uuid4

import pytest
from conftest import connect, create_workflow_goal
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from p05_support import scoped
from p07.minio_fixture import private_bucket
from p08_support import publication
from p09_support import create_events, feed_process, rows
from p13.recovery_support import (
    postgres_base,
    postgres_checkpoint,
    restored_postgres,
    stop_and_backup_temporal,
    temporal_server,
)
from pydantic import SecretBytes
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.learning_boundary.archive import checkpoint, open_archive, restore_receipt
from buddy.secrets import FixtureKeyRing, fixture_key_ref
from buddy.verification.corrections import apply_review
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker
from child_ai.ingestion.pull_worker import PullWorker
from child_ai.store import Store
from common.actor import Actor, ProjectScope
from executor.service import Executor
from integrations.github.reconcile import GitReadback
from integrations.github.write_adapter import GitWriteAdapter
from integrations.object_store import BlobError, EncryptionEvidence
from integrations.object_store.minio import EncryptedMinio
from integrations.provider_types import FakeMode

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.chaos]


async def _park(db, address, goal, queue):
    client = await Client.connect(address, identity="p13-source-readback")
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    handle = client.get_workflow_handle(workflow_id(goal))
    try:
        relay = Relay(bridge, client, queue)
        assert await relay.deliver_one() == "DELIVERED"
        async with build_worker(
            client,
            GoalActivities(engine, fixture=FixtureBehavior(ask_owner=True)),
            task_queue=queue,
        ):
            async with asyncio.timeout(15):
                while (snapshot := await handle.query("snapshot"))["phase"] != "WAITING_OWNER":
                    await asyncio.sleep(0.035)
            history = await handle.fetch_history()
            return snapshot["question_id"], tuple(
                event.SerializeToString(deterministic=True) for event in history.events
            )
    finally:
        await asyncio.gather(engine.dispose(), bridge.dispose())


def _answer(db, question):
    route = f"/api/v1/questions/{question}"
    with TestClient(create_app(db.settings, db.gateway, fixture_surface="p09")) as api:
        preview = api.get(route, **scoped(db))
        assert preview.status_code == 200
        assert api.get(route, **scoped(db, "b")).status_code == 404
        view = preview.json()
        assert view["state"] == "OPEN"
        options = scoped(db)
        options["headers"]["Idempotency-Key"] = str(uuid4())
        args = dict(
            **options,
            json={
                "schema_version": 2,
                "expected_version": view["version"],
                "decision_digest": view["decision_digest"],
                "response_kind": "choice",
                "choice_id": "continue",
            },
        )
        results = [api.post(route + "/answer", **args) for _ in range(2)]
        assert [result.status_code for result in results] == [202, 202]
        assert results[0].json() == results[1].json()


async def _resume(db, address, goal, queue, question, original_history):
    client = await Client.connect(address, identity="p13-restored-worker")
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    handle = client.get_workflow_handle(workflow_id(goal))
    try:
        restored = await handle.fetch_history()
        # Protobuf map order is not semantic. Compare deterministic bytes for
        # each event, preserving event order and every metadata value.
        assert (
            tuple(event.SerializeToString(deterministic=True) for event in restored.events)
            == original_history
        )
        async with build_worker(
            client,
            GoalActivities(engine, fixture=FixtureBehavior(ask_owner=True)),
            task_queue=queue,
        ):
            await asyncio.to_thread(_answer, db, question)
            assert await Relay(bridge, client, queue).deliver_one() == "DELIVERED"
            assert await asyncio.wait_for(handle.result(), timeout=15) == "COMPLETED"
            return len(original_history)
    finally:
        await asyncio.gather(engine.dispose(), bridge.dispose())


async def _unknown(db, storage):
    provider = GitWriteAdapter(db.provider.url(), FakeMode.COMMIT_THEN_TIMEOUT)
    async with publication(db, storage, github=provider) as run:
        await run.create()
        action = await run.propose(next(iter(run.environments)), approve=True)
        assert await run.executor.execute(str(action)) == "UNKNOWN"
        return action


async def _hold_receipted_artifacts(db, store):
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    try:
        broker = ArtifactService(engine, store)
        for artifact, project, actor in rows(
            db, "SELECT DISTINCT artifact_id,project_id,actor_id FROM executor.github_receipts"
        ):
            await broker.hold(ProjectScope(project, Actor(actor)), artifact, "audit")
    finally:
        await engine.dispose()


def _links(db):
    return rows(
        db,
        """
        SELECT r.action_id,r.artifact_id,r.receipt_digest,r.artifact_sha256,
               a.key_ref,a.retain_until,h.reason,l.operation
        FROM executor.github_receipts r
        JOIN artifacts.github_actions l ON (l.action_id,l.artifact_id,l.artifact_sha256)=
            (r.action_id,r.artifact_id,r.artifact_sha256)
        JOIN artifacts.artifacts a ON (a.id,a.project_id,a.actor_id,a.sha256)=
            (r.artifact_id,r.project_id,r.actor_id,r.artifact_sha256)
        JOIN artifacts.holds h ON h.artifact_id=a.id
        ORDER BY r.action_id,h.reason
        """,
    )


def _artifacts(db, source, key_refs):
    objects = {}
    for obj, mode, key, digest in rows(
        db,
        "SELECT object_ref,mode,key_ref,sha256 FROM artifacts.artifacts WHERE state='ready'",
    ):
        metadata = EncryptionEvidence(mode, key, digest)
        sealed = source.bucket.fetch(obj)
        plain = source.get(obj, metadata)
        assert sha256(plain).hexdigest() == digest and plain not in sealed
        objects[obj] = (metadata, sealed)
    assert objects and {metadata.key_ref for metadata, _ in objects.values()} == set(key_refs)
    return objects


class NoWrite:
    def __init__(self, direction):
        self.direction = direction

    async def execute(self, *_args):
        raise AssertionError("restored fixtures must never issue a new provider write")

    async def reconcile(self, *args):
        return await self.direction.reconcile(*args)


async def _reconcile(db, action):
    engine = create_async_engine(db.executor.url(), hide_parameters=True)
    reader = NoWrite(GitReadback(db.github_reader.url()))
    try:
        off = Executor(engine, reader)
        assert await off.execute(str(action)) == "UNKNOWN"
        assert await off.reconcile(str(action)) == "UNKNOWN"
        verified = Executor(engine, reader, github=reader)
        assert await verified.reconcile(str(action)) == "SUCCEEDED"
        assert await verified.execute(str(action)) == "SUCCEEDED"
    finally:
        await engine.dispose()


def _envelope_keys(directory, wrapping, keys, refs):
    # Dedicated operator custody: versioned key bytes are never kept in the Pg/WAL
    # backup or as plaintext on disk. No key or capsule data is put in test output.
    directory.mkdir(mode=0o700)
    for version, (key, ref) in enumerate(zip(keys, refs, strict=True), 1):
        nonce = urandom(12)
        encrypted = AESGCM(wrapping).encrypt(nonce, key.get_secret_value(), ref.encode())
        path = directory / f"key-v{version}.capsule"
        path.touch(mode=0o600)
        path.write_bytes(nonce + encrypted)


def _read_keys(directory, wrapping, refs):
    result = {}
    for version, ref in enumerate(refs, 1):
        blob = (directory / f"key-v{version}.capsule").read_bytes()
        decoded = SecretBytes(AESGCM(wrapping).decrypt(blob[:12], blob[12:], ref.encode()))
        assert fixture_key_ref(version, decoded) == ref
        result[ref] = decoded
    return result


def _archive_learning(db, learner, path, key):
    with (
        feed_process(db) as client,
        connect(learner.learner, autocommit=True) as conn,
        connect(db.admin, autocommit=True) as operator,
    ):
        store = Store(conn)
        pull = PullWorker(store, client)
        assert pull.poll() == 2 and store.cursor(db.stream) == 2
        operator.execute("SET ROLE buddy_learning_archive")
        receipt = checkpoint(operator, db.stream, 2, key=key, path=path, approval_id=uuid4())
        [original] = rows(
            db,
            "SELECT event_id FROM learning.experience_outbox WHERE stream_id=%s AND seq=1",
            db.stream,
        )
        operator.execute("SET ROLE buddy_learning_reviewer")
        apply_review(
            operator,
            original[0],
            1,
            reason="verified_regression",
            predicates=(False, True, True),
            evidence_digest="a" * 64,
        )
        apply_review(
            operator, original[0], 2, reason="authorized_deletion", evidence_digest="b" * 64
        )
        assert pull.poll() == 2 and store.cursor(db.stream) == 4
        assert len(store.effective(db.stream)) == 1
        assert rows(db, "SELECT through_seq FROM learning.feed_delivery_offsets") == [(4,)]
        return receipt, store.checksum(db.stream)


def _restore_learner(db, learner, receipt, path, key, checksum):
    with (
        feed_process(db) as client,
        connect(learner.learner, autocommit=True) as conn,
        connect(db.admin, autocommit=True) as operator,
    ):
        operator.execute("SET ROLE buddy_learning_archive")
        assert restore_receipt(operator, db.stream, 2) == receipt
        store = Store(conn)
        poller = PullWorker(store, client)
        assert poller.poll() == 0 and db.stream in poller.checkpoint_required
        for item in open_archive(receipt, key=key, path=path):
            assert store.apply(db.stream, item) == "applied"
        assert poller.poll() == 2
        assert store.cursor(db.stream) == 4 and store.checksum(db.stream) == checksum
        assert rows(db, "SELECT through_seq FROM learning.feed_delivery_offsets") == [(4,)]


@pytest.mark.gate("P13-T05")
@pytest.mark.gate("P13-T09")
@pytest.mark.gate("P13-T10")
def test_p13_coordinated_clean_recovery(
    learning_database, learner_database, restored_database, tmp_path, record_property
):
    db = learning_database
    old, new = SecretBytes(urandom(32)), SecretBytes(urandom(32))
    v1, v2 = fixture_key_ref(1, old), fixture_key_ref(2, new)
    wrapping = urandom(32)
    custody = tmp_path / "separate-key-custody"
    _envelope_keys(custody, wrapping, (old, new), (v1, v2))
    archive_path, archive_key = tmp_path / "learning-prefix.enc", SecretBytes(urandom(32))
    history_path = tmp_path / "temporal-history.sqlite"
    queue = f"p13-recovery-{uuid4().hex}"
    with connect(db.admin) as conn:
        conn.execute("CREATE TABLE public.p13_recovery_witness(witness text PRIMARY KEY)")
    with private_bucket() as source_bucket, temporal_server() as (temporal_name, initial_address):
        initial = EncryptedMinio(source_bucket, FixtureKeyRing(v1, {v1: old}))
        complete = create_events(db, initial)
        asyncio.run(_hold_receipted_artifacts(db, initial))
        resume_goal = create_workflow_goal(db)
        question, original_history = asyncio.run(_park(db, initial_address, resume_goal, queue))
        rotated = EncryptedMinio(source_bucket, FixtureKeyRing(v2, {v1: old, v2: new}))
        unknown = asyncio.run(_unknown(db, rotated))
        receipt, learner_checksum = _archive_learning(
            db, learner_database, archive_path, archive_key
        )
        objects = _artifacts(db, rotated, (v1, v2))
        joins = _links(db)
        assert joins and {row[4] for row in joins} == {v1}
        effects = rows(
            db,
            "SELECT action_id,receipt_digest FROM fake_provider.github_effects ORDER BY action_id",
        )
        assert len(effects) == 3
        assert rows(db, "SELECT state FROM executor.action_ledger WHERE action_id=%s", unknown) == [
            ("UNKNOWN",)
        ]
        history_digest = stop_and_backup_temporal(temporal_name, history_path)
        with postgres_base(db.admin) as (source, remote, backup_role):
            # This committed marker exists only in the streamed backup WAL.
            with connect(db.admin) as conn:
                conn.execute("INSERT INTO public.p13_recovery_witness VALUES ('at_point')")
            pg_archive = tmp_path / "postgres"
            target, cut, inventory, backup_size = postgres_checkpoint(
                db.admin, source=source, remote=remote, output=pg_archive
            )
        source_ca = source_bucket.endpoint.ca_pem

    start = monotonic()  # Simulated loss of the source bundle after the coordinated cut.
    with (
        restored_postgres(db, pg_archive, target, inventory, backup_role) as restored,
        temporal_server(backup=history_path) as (_, restored_address),
        private_bucket() as storage,
    ):
        assert restored.admin.port != db.admin.port and restored_address != initial_address
        assert rows(restored, "SELECT witness FROM public.p13_recovery_witness") == [("at_point",)]
        assert rows(db, "SELECT witness FROM public.p13_recovery_witness ORDER BY witness") == [
            ("after_point",),
            ("at_point",),
        ]
        assert sha256(history_path.read_bytes()).hexdigest() == history_digest
        assert storage.endpoint.ca_pem != source_ca
        assert joins == _links(restored)
        assert rows(
            restored,
            "SELECT count(*) FROM verification.verified_outcomes WHERE goal_id=%s",
            complete,
        ) == [(2,)]

        with pytest.raises(InvalidTag):
            _read_keys(custody, urandom(32), (v1, v2))
        keys = _read_keys(custody, wrapping, (v1, v2))
        sealed = EncryptedMinio(storage, FixtureKeyRing(v2, keys))
        missing_old = EncryptedMinio(storage, FixtureKeyRing(v2, {v2: keys[v2]}))
        missing = 0
        for obj, (metadata, encrypted) in objects.items():
            with pytest.raises(BlobError):
                storage.fetch(obj)
            storage.create(obj, encrypted)
            assert sha256(sealed.get(obj, metadata)).hexdigest() == metadata.sha256
            if metadata.key_ref == v1:
                with pytest.raises(BlobError, match="key unavailable"):
                    missing_old.get(obj, metadata)
                missing += 1
        assert missing > 0

        # Verify real user scope without exposing storage keys in the gateway.
        with TestClient(
            create_app(
                restored.settings,
                restored.gateway,
                fixture_surface="p09",
                artifact_store=sealed.read_only(),
            )
        ) as api:
            ref = f"/api/v1/artifacts/{joins[0][1]}/download"
            owner = api.get(ref, **scoped(restored))
            assert owner.status_code == 200 and sha256(owner.content).hexdigest() == joins[0][3]
            assert api.get(ref, **scoped(restored, "b")).status_code == 404

        assert rows(
            restored, "SELECT state FROM executor.action_ledger WHERE action_id=%s", unknown
        ) == [("UNKNOWN",)]
        assert (
            rows(
                restored,
                "SELECT action_id,receipt_digest FROM fake_provider.github_effects ORDER BY action_id",
            )
            == effects
        )
        asyncio.run(_reconcile(restored, unknown))
        assert rows(
            restored,
            "SELECT state,attempt_no,reconcile_count FROM executor.action_ledger WHERE action_id=%s",
            unknown,
        ) == [("SUCCEEDED", 1, 1)]
        assert (
            rows(
                restored,
                "SELECT action_id,receipt_digest FROM fake_provider.github_effects ORDER BY action_id",
            )
            == effects
        )
        _restore_learner(
            restored, restored_database, receipt, archive_path, archive_key, learner_checksum
        )
        old_events = asyncio.run(
            _resume(restored, restored_address, resume_goal, queue, question, original_history)
        )
        assert rows(
            restored, "SELECT count(*) FROM owner_decisions.answers WHERE question_id=%s", question
        ) == [(1,)]
        ready = monotonic()

    rpo, rto = max(0.0, start - cut), ready - start
    assert rpo <= 300 and rto <= 3600
    record_property("rpo_seconds_cut_to_simulated_loss", round(rpo, 3))
    record_property("rto_seconds_restore_to_verification", round(rto, 3))
    record_property("pg_backup_bytes", backup_size)
    record_property("after_point_writes_excluded", 1)
    record_property("temporal_history_events_restored", old_events)
    record_property("encrypted_artifacts_restored", len(objects))
    record_property("old_keys_required_after_rotation", missing)
    record_property("restored_learner_cursor", 4)
    record_property("unknown_actions_redispatched", 0)
