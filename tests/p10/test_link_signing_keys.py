"""Regression: the bearer token on a private link is not its response-signing key.

A party that sees only the bearer token (for example an observer of the plaintext
local fixture wire) must not be able to forge a signed feed or advice response.
"""

import http.client
from secrets import token_hex

import pytest
from fastapi.testclient import TestClient
from p10.test_advice_api import _abstain, context
from pydantic import SecretStr

from buddy.learning_boundary.service import create_app as create_feed
from buddy.shadow_observer.client import AdviceClient
from child_ai.advice_api import create_app as create_advice
from child_ai.ingestion.pull_worker import FeedClient, FeedUnavailable
from common.advice_auth import (
    ADVICE_PATH,
    AVAILABLE_HEADER,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    advice_signature,
)
from common.database import DatabaseSettings
from common.experience import canonical
from common.feed_auth import feed_signature

_STREAMS = "/internal/v1/learning/streams?limit=50"


@pytest.mark.gate("P09-T07")
@pytest.mark.gate("P10-T07")
@pytest.mark.security
def test_every_link_endpoint_refuses_a_bearer_token_reused_as_signing_key():
    token = token_hex(32)
    feed_db = DatabaseSettings(user="buddy_learning_feed", password=SecretStr(token_hex(32)))
    for build in (
        lambda key: FeedClient("learning-feed", 8080, token, key),
        lambda key: AdviceClient("child-advice", 8080, token, key),
        lambda key: create_feed(feed_db, token=token, signing_key=key, consumer="learner_fixture"),
        lambda key: create_advice(token=token, signing_key=key, lookup=lambda _: ({}, None)),
    ):
        for unusable in (token, "", "A" * 64, token[:-1]):
            with pytest.raises(ValueError):
                build(unusable)
        build(token_hex(32))


@pytest.mark.gate("P09-T07")
@pytest.mark.security
def test_feed_reply_forged_with_sniffed_bearer_token_is_rejected(monkeypatch):
    token, key = token_hex(32), token_hex(32)
    seen: dict[str, str] = {}

    class Response:
        status = 200

        def __init__(self, body: bytes, signature: str) -> None:
            self.body, self.signature = body, signature

        def getheaders(self):
            return [("X-Buddy-Feed-Signature", self.signature)]

        def read(self, cap):
            return self.body[:cap]

    class ObservedWire:
        """Stands in for a network observer on the plaintext fixture link."""

        forge = True

        def __init__(self, host, port, *, timeout):
            pass

        def request(self, method, path, body, headers):
            seen.update(headers)

        def getresponse(self):
            nonce = seen["X-Buddy-Feed-Nonce"]
            body = b'{"forged":true}'
            sniffed = seen["Authorization"].removeprefix("Bearer ")
            secret = sniffed if self.forge else key
            return Response(body, feed_signature(secret, nonce, 200, body))

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", ObservedWire)
    client = FeedClient("learning-feed", 8080, token, key)
    with pytest.raises(FeedUnavailable):
        client.request("GET", _STREAMS)
    assert seen["Authorization"] == f"Bearer {token}"
    assert key not in str(seen)
    ObservedWire.forge = False
    assert client.request("GET", _STREAMS) == (200, b'{"forged":true}')


@pytest.mark.gate("P10-T07")
@pytest.mark.security
def test_advice_server_signs_with_key_that_bearer_holder_cannot_reproduce():
    token, key = token_hex(32), token_hex(32)
    request = context()

    def lookup(checked):
        from datetime import datetime

        return _abstain(checked), datetime.fromisoformat(checked["as_of"])

    nonce = token_hex(16)
    with TestClient(create_advice(token=token, signing_key=key, lookup=lookup)) as api:
        reply = api.post(
            ADVICE_PATH,
            content=canonical(request),
            headers={
                "Authorization": f"Bearer {token}",
                NONCE_HEADER: nonce,
                "Content-Type": "application/json",
            },
        )
    assert reply.status_code == 200
    when, signature = reply.headers[AVAILABLE_HEADER], reply.headers[SIGNATURE_HEADER]
    assert signature == advice_signature(key, nonce, 200, when, reply.content)
    assert signature != advice_signature(token, nonce, 200, when, reply.content)


@pytest.mark.gate("P09-T07")
@pytest.mark.security
def test_feed_service_reads_separate_signing_key_from_its_environment(monkeypatch):
    from buddy.learning_boundary.feed import Feed

    token, key = token_hex(32), token_hex(32)
    body = canonical({"schema_version": 2, "streams": [], "next_after": None})

    async def streams(self, after, limit):
        return body

    monkeypatch.setattr(Feed, "streams", streams)
    for name, value in {
        "BUDDY_DB_USER": "buddy_learning_feed",
        "BUDDY_DB_PASSWORD": token_hex(32),
        "BUDDY_LEARNING_TOKEN": token,
        "BUDDY_LEARNING_SIGNING_KEY": token,
        "BUDDY_LEARNING_CONSUMER": "learner_fixture",
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        create_feed()
    monkeypatch.setenv("BUDDY_LEARNING_SIGNING_KEY", key)
    nonce = token_hex(16)
    with TestClient(create_feed()) as api:
        reply = api.get(
            _STREAMS, headers={"Authorization": f"Bearer {token}", "X-Buddy-Feed-Nonce": nonce}
        )
    assert reply.status_code == 200 and reply.content == body
    assert reply.headers["X-Buddy-Feed-Signature"] == feed_signature(key, nonce, 200, body)
