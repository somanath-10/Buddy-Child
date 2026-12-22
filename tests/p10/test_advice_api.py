"""P10 read-only learner advice and bounded, authenticated observer transport."""

import asyncio
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from time import monotonic

import psycopg
import pytest
from conftest import connect
from fastapi.testclient import TestClient
from p09.test_ingestion import entry, root_event
from pydantic import SecretStr

from buddy.shadow_observer.client import AdviceClient, AdviceUnavailable, InvalidAdvice
from child_ai.advice_api import create_app
from child_ai.migrate import upgrade
from child_ai.snapshots import publish_snapshot
from child_ai.store import Store
from common.advice import validate_advice
from common.advice_auth import (
    ADVICE_PATH,
    AVAILABLE_HEADER,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    advice_signature,
    utc_time,
)
from common.experience import canonical


def context():
    return {
        "schema_version": 2,
        "context_id": f"context_{token_hex(16)}",
        "as_of": utc_time(datetime.now(UTC)),
        "task_type": "regression_test",
        "complexity": "low",
        "environment": "synthetic",
        "agent_major_version": 1,
        "strategy_catalog_version": 1,
        "selector_version": 1,
        "verification_rule_version": 1,
        "allowed_strategy_ids": ["test_first"],
    }


def _abstain(request):
    return {
        "schema_version": 2,
        "context_id": request["context_id"],
        "advice_id": f"advice_{token_hex(16)}",
        "learner_version": "beta_v1",
        "data_as_of": request["as_of"],
        "watermarks": [],
        "mode": "L0",
        "abstain": True,
        "reason": "insufficient_data",
        "ranked": [],
    }


@pytest.mark.gate("P10-T07")
@pytest.mark.integration
@pytest.mark.security
def test_p10_t07_real_read_only_advice_projection_is_scoped(
    learner_database, monkeypatch, record_property
):
    db = learner_database
    token, signing_key = token_hex(32), token_hex(32)
    reader_password = token_hex(32)
    with connect(db.admin, autocommit=True) as admin:
        upgrade(
            admin,
            db.learner.password.get_secret_value(),
            advice_password=reader_password,
            through=3,
        )
    stream = f"stream_{token_hex(16)}"
    other = f"stream_{token_hex(16)}"
    with connect(db.learner, autocommit=True) as learner:
        store = Store(learner)
        for seq in range(1, 21):
            event = root_event(seq, stream=stream)
            if seq > 18:
                event |= {"label": "failure", "test_passed": False}
            assert store.apply(stream, entry(event)) == "applied"
        foreign = root_event(1, stream=other, key=f"event_{token_hex(16)}")
        assert store.apply(other, entry(foreign)) == "applied"
    with connect(db.admin, autocommit=True) as admin:
        admin.execute("SET ROLE child_snapshot_writer")
        snapshot = publish_snapshot(admin, [stream], expected_generation=0)
    reader = db.admin.model_copy(
        update={"user": "child_advice_reader", "password": SecretStr(reader_password)}
    )
    with connect(reader, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM learner.read_snapshot()").fetchone() == (1,)
        for query in (
            "SELECT * FROM learner.contributions",
            "SELECT * FROM learner.receipts",
            "SELECT * FROM learner.strategy_stats",
            "UPDATE learner.snapshot_pointer SET generation=100",
            "DELETE FROM learner.snapshot_versions",
            "SELECT learner.activate_snapshot('beta_v1',0)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)
    for key, value in {
        "CHILD_ADVICE_TOKEN": token,
        "CHILD_ADVICE_SIGNING_KEY": signing_key,
        "CHILD_ADVICE_DB_PASSWORD": reader_password,
        "CHILD_DB_HOST": db.admin.host,
        "CHILD_DB_PORT": str(db.admin.port),
        "CHILD_DB_NAME": db.admin.name,
    }.items():
        monkeypatch.setenv(key, value)
    headers = {"Authorization": f"Bearer {token}", NONCE_HEADER: token_hex(16)}
    request = {**context(), "as_of": utc_time(snapshot.available_at + timedelta(milliseconds=1))}
    with TestClient(create_app()) as api:
        good = api.post(ADVICE_PATH, headers=headers, json=request)
        assert good.status_code == 200
        result = validate_advice(good.json(), request)
        assert result["learner_version"] == snapshot.learner_version
        assert result["watermarks"] == [{"stream_id": stream, "seq": 20}]
        assert other not in good.text and "outcome_opaque_id" not in good.text
        assert good.headers[AVAILABLE_HEADER] == utc_time(snapshot.available_at)
        assert good.headers[SIGNATURE_HEADER] == advice_signature(
            signing_key, headers[NONCE_HEADER], 200, good.headers[AVAILABLE_HEADER], good.content
        )
        assert result["abstain"] is False, result["reason"]
        assert (result["ranked"][0]["trials"], result["ranked"][0]["successes"]) == (20, 18)
        assert (
            api.post(ADVICE_PATH, headers=headers, json={**request, "stream_id": other}).status_code
            == 400
        )
        before_release = {
            **request,
            "as_of": utc_time(snapshot.available_at - timedelta(microseconds=1)),
        }
        early = api.post(ADVICE_PATH, headers=headers, json=before_release)
        assert early.status_code == 200
        # A model published after the decision was not available then; it is not stale.
        assert early.json()["reason"] == "unavailable" and not early.json()["ranked"]
        assert early.json()["learner_version"] == snapshot.learner_version
        assert early.headers[AVAILABLE_HEADER] == utc_time(snapshot.available_at)
    record_property("advice_reader_denied_operations", 6)
    record_property("projection_scoped_streams", 1)
    record_property("later_snapshot_did_not_rank", True)


@pytest.mark.gate("P10-T07")
def test_advice_app_rejects_unscoped_authority_unbounded_and_ambiguous_input():
    def mock(_request):
        pytest.fail("invalid request reached snapshot lookup")

    token = token_hex(32)
    headers = {"Authorization": f"Bearer {token}", NONCE_HEADER: token_hex(16)}
    request = context()
    with TestClient(create_app(token=token, signing_key=token_hex(32), lookup=mock)) as api:
        assert api.post(ADVICE_PATH, json=request).status_code == 401
        duplicated = list(headers.items()) + [("Authorization", f"Bearer {token}")]
        assert api.post(ADVICE_PATH, headers=duplicated, json=request).status_code == 401
        assert (
            api.post(
                ADVICE_PATH, headers={**headers, NONCE_HEADER: "absent"}, json=request
            ).status_code
            == 400
        )
        assert (
            api.post(ADVICE_PATH + "?project=anything", headers=headers, json=request).status_code
            == 400
        )
        assert (
            api.post(ADVICE_PATH, headers=headers, json={**request, "execute": "raw"}).status_code
            == 400
        )
        assert api.post(ADVICE_PATH, headers=headers, content=b"{}").status_code == 415
        typed = {**headers, "Content-Type": "application/json"}
        assert api.post(ADVICE_PATH, headers=typed, content=b"x" * 2049).status_code == 413
        assert (
            api.post(ADVICE_PATH, headers=typed, content=iter((b"x" * 2048, b"y"))).status_code
            == 413
        )
        dupe = b'{"schema_version":2,' + canonical(request)[1:]
        assert api.post(ADVICE_PATH, headers=typed, content=dupe).status_code == 400
        assert api.put(ADVICE_PATH, headers=headers, json=request).status_code == 405
        assert api.get("/docs", headers=headers).status_code == 404


@pytest.mark.gate("P10-T07")
@pytest.mark.gate("P10-T08")
@pytest.mark.chaos
@pytest.mark.parametrize(
    "example", ["valid", "tampered-time", "hostile-fields", "drip", "bearer-signed"]
)
def test_private_advice_wire_validates_signature_scope_and_whole_deadline(example):
    token, key = token_hex(32), token_hex(32)
    request = context()
    finished = asyncio.Event()

    async def peer(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            assert head.startswith(f"POST {ADVICE_PATH} HTTP/1.1\r\n")
            fields = dict(line.split(": ", 1) for line in head.split("\r\n")[1:] if line)
            assert fields["Authorization"] == f"Bearer {token}"
            assert await reader.readexactly(int(fields["Content-Length"])) == canonical(request)
            when = utc_time(datetime.fromisoformat(request["as_of"]))
            answer = _abstain(request)
            if example == "hostile-fields":
                answer["execution_grant"] = "synthetic"
            body = canonical(answer)
            # "bearer-signed" is a party that saw only the bearer token on the wire.
            secret = token if example == "bearer-signed" else key
            signature = advice_signature(secret, fields[NONCE_HEADER], 200, when, body)
            if example == "tampered-time":
                when = utc_time(datetime.fromisoformat(when) - timedelta(seconds=1))
            packet = (
                f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n{AVAILABLE_HEADER}: {when}\r\n"
                f"{SIGNATURE_HEADER}: {signature}\r\n\r\n"
            ).encode()
            if example == "drip":
                # Each byte arrives before a socket-idle timeout; total must still expire.
                for chunk in (packet[:4], packet[4:8], packet[8:12], packet[12:] + body):
                    writer.write(chunk)
                    await writer.drain()
                    await asyncio.sleep(0.13)
            else:
                writer.write(packet + body)
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            finished.set()

    async def case():
        server = await asyncio.start_server(peer, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            client = AdviceClient("127.0.0.1", port, token, key)
            if example == "valid":
                reply = await client.rank(request)
                assert reply.advice["abstain"] is True
                assert reply.snapshot_available_at == datetime.fromisoformat(request["as_of"])
            elif example == "drip":
                begin = monotonic()
                with pytest.raises(AdviceUnavailable, match="^ADVICE_UNAVAILABLE$"):
                    await client.rank(request)
                assert monotonic() - begin < 0.45
            else:
                with pytest.raises(InvalidAdvice):
                    await client.rank(request)
        await asyncio.wait_for(finished.wait(), 2)

    asyncio.run(case())
