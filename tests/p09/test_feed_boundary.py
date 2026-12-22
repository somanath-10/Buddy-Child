"""Private learning API requests and exact-byte fixture wire authentication."""

from contextlib import asynccontextmanager
from hmac import digest
from secrets import token_hex

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from buddy.learning_boundary.feed import Feed, FeedError
from buddy.learning_boundary.service import STREAMS, create_app
from common.database import DatabaseSettings
from common.experience import canonical


@pytest.fixture
def wire():
    token, key = token_hex(32), token_hex(32)
    stream = f"stream_{token_hex(16)}"
    credential = DatabaseSettings(user="buddy_learning_feed", password=SecretStr(token_hex(32)))
    with TestClient(
        create_app(credential, token=token, signing_key=key, consumer="learner_fixture")
    ) as api:
        yield api, (token, key), stream, {"Authorization": f"Bearer {token}"}


def _ack_body(stream):
    return {
        "schema_version": 2,
        "consumer_id": "learner_fixture",
        "stream_id": stream,
        "through_seq": 1,
        "last_event_id": f"event_{token_hex(16)}",
        "last_event_digest": token_hex(32),
    }


@pytest.mark.gate("P09-T08")
def test_feed_rejects_unauthenticated_ambiguous_and_out_of_scope_requests(wire):
    api, (token, _), stream, auth = wire
    route = f"{STREAMS}/{stream}/events"
    assert api.get(STREAMS).status_code == 401
    assert api.get(STREAMS, headers=[("Authorization", f"Bearer {token}")] * 2).status_code == 401
    assert api.post(route, headers=auth).status_code == 405
    assert api.get("/docs", headers=auth).status_code == 404
    assert api.get(f"{STREAMS}/", headers=auth, follow_redirects=False).status_code == 404
    for query in (
        "",
        "?after_seq=-1",
        "?after_seq=0&limit=101",
        "?after_seq=0&limit=1&limit=20",
        "?after_seq=0&project=raw-sensitive-identifier",
        "?after_seq=0&after_seq=100",
        "?after_seq=9007199254740992",
        "?after_seq=0&limit=" + "1" * 260,
    ):
        response = api.get(route + query, headers=auth)
        assert response.status_code == 400
        assert response.json() == {"error": "INVALID_REQUEST"}
    assert api.get(f"{STREAMS}/untrusted/events?after_seq=0", headers=auth).status_code == 400


@pytest.mark.gate("P09-T09")
def test_ack_body_is_bounded_and_scope_is_not_set_by_caller(wire):
    api, _, stream, auth = wire
    route = f"{STREAMS}/{stream}/ack"
    payload = _ack_body(stream)
    content_type = {**auth, "Content-Type": "application/json"}
    assert api.post(route, headers=auth, content=b"{}").status_code == 415
    assert api.post(route, headers=content_type, content=b"X" * 2049).status_code == 413
    assert (
        api.post(route, headers=content_type, content=iter((b"X" * 2048, b"X"))).status_code == 413
    )
    assert (
        api.post(
            route,
            headers=content_type,
            content=b'{"schema_version":2,' + canonical(payload)[1:],
        ).status_code
        == 400
    )
    assert api.post(route, headers=auth, json={**payload, "through_seq": True}).status_code == 400
    assert api.post(route, headers=auth, json={**payload, "schema_version": 3}).status_code == 400
    assert api.post(route, headers=auth, json={**payload, "untrusted": "raw value"}).json() == {
        "error": "INVALID_REQUEST",
    }
    assert (
        api.post(route, headers=auth, json={**payload, "consumer_id": "other"}).status_code == 403
    )
    assert (
        api.post(
            route,
            headers=auth,
            json={**payload, "stream_id": f"stream_{token_hex(16)}"},
        ).status_code
        == 403
    )
    assert api.post(f"{route}?through_seq=1", headers=auth, json=payload).status_code == 400


@pytest.mark.gate("P09-T08")
def test_feed_authenticates_exact_response_nonce_status_and_bytes(wire, monkeypatch):
    api, (token, key), stream, auth = wire
    nonce = token_hex(16)

    async def empty(self, stream_id, after, limit, last):
        assert (stream_id, after, limit, last) == (stream, 0, 50, None)
        return canonical(
            {
                "schema_version": 2,
                "stream_id": stream,
                "after_seq": 0,
                "high_watermark": 0,
                "next_after_seq": 0,
                "events": [],
                "has_more": False,
            }
        )

    monkeypatch.setattr(Feed, "page", empty)

    def signature(nonce_text, status, body, secret=key):
        material = b"buddy-p09-feed-v2\0" + nonce_text.encode() + b"\0"
        return digest(
            bytes.fromhex(secret),
            material + str(status).encode() + b"\0" + body,
            "sha256",
        ).hex()

    route = f"{STREAMS}/{stream}/events"
    headers = {**auth, "X-Buddy-Feed-Nonce": nonce}
    result = api.get(f"{route}?after_seq=0", headers=headers)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    assert result.headers.get_list("X-Buddy-Feed-Signature") == [
        signature(nonce, 200, result.content)
    ]
    assert result.headers["X-Buddy-Feed-Signature"] != signature(nonce, 409, result.content)
    # The bearer token that crosses the wire is not the response-signing key.
    assert result.headers["X-Buddy-Feed-Signature"] != signature(nonce, 200, result.content, token)
    assert result.headers["X-Buddy-Feed-Signature"] != signature(token_hex(16), 200, result.content)
    assert result.headers["X-Buddy-Feed-Signature"] != signature(nonce, 200, result.content + b" ")
    denied = api.get(f"{route}?after_seq=-1", headers=headers)
    assert denied.status_code == 400
    assert denied.headers["X-Buddy-Feed-Signature"] == signature(nonce, 400, denied.content)
    assert (
        api.get(f"{route}?after_seq=0", headers={**headers, "X-Buddy-Feed-Nonce": "x"}).status_code
        == 400
    )


@pytest.mark.gate("P09-T08")
def test_feed_validation_rolls_back_unsendable_page_and_shaped_ack():
    import asyncio

    stream = f"stream_{token_hex(16)}"
    ack = _ack_body(stream)
    stored = [
        {
            "schema_version": 2,
            "stream_id": stream,
            "after_seq": 0,
            "high_watermark": 1,
            "next_after_seq": 1,
            "events": [],
            "has_more": False,
        },
        {**ack, "through_seq": 2},
    ]
    tx = []

    class Connection:
        async def scalar(self, statement, args):
            assert args["consumer"] == "learner_fixture"
            return stored.pop(0)

    class Engine:
        @asynccontextmanager
        async def begin(self):
            try:
                yield Connection()
            except FeedError:
                tx.append("rollback")
                raise
            tx.append("commit")

    async def reject_invalid():
        feed = Feed(Engine(), "learner_fixture")
        with pytest.raises(FeedError, match="^FEED_UNAVAILABLE$"):
            await feed.page(stream, 0, 1)
        with pytest.raises(FeedError, match="^FEED_UNAVAILABLE$"):
            await feed.ack(
                stream, 1, ack["last_event_id"], ack["last_event_digest"], canonical(ack)
            )

    asyncio.run(reject_invalid())
    assert not stored and tx == ["rollback", "rollback"]
