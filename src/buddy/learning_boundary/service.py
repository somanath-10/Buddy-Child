"""Private fixture feed app; not mounted in Buddy's public gateway."""

import argparse
import asyncio
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hmac import compare_digest

from fastapi import FastAPI, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from buddy.learning_boundary.feed import STREAM_ID, Feed, FeedError
from common.database import DatabaseSettings
from common.experience import MAX_SEQ, canonical, validate_ack, validate_pull
from common.feed_auth import feed_signature, require_link_secrets
from common.private_listener import listener_tls_files, loopback_connection
from common.strict_json import decode_json

STREAMS = "/internal/v1/learning/streams"
PORT = 8080
_MAX_BODY = 2048
_MAX_QUERY = 256
_TIMEOUT = 2
_TOKEN = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_CONSUMER = "learner_fixture"
_UINT = re.compile(r"0|[1-9][0-9]{0,15}")
_EVENT = re.compile(r"event_[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_LOG = logging.getLogger(__name__)


def _query(request: Request, allowed: set[str]) -> dict[str, str]:
    if len(request.scope["query_string"]) > _MAX_QUERY:
        raise FeedError(400, "INVALID_REQUEST")
    items = request.query_params.multi_items()
    params = dict(items)
    if len(items) != len(params) or params.keys() - allowed:
        raise FeedError(400, "INVALID_REQUEST")
    return params


def _number(raw: str, *, lower: int, upper: int) -> int:
    if not _UINT.fullmatch(raw) or not lower <= (value := int(raw)) <= upper:
        raise FeedError(400, "INVALID_REQUEST")
    return value


def _stream(value: str) -> str:
    if not STREAM_ID.fullmatch(value):
        raise FeedError(400, "INVALID_REQUEST")
    return value


async def _json_body(request: Request) -> object:
    types = request.headers.getlist("content-type")
    encodings = request.headers.getlist("content-encoding")
    lengths = request.headers.getlist("content-length")
    if (
        len(types) != 1
        or types[0].partition(";")[0].strip().lower() != "application/json"
        or encodings not in ([], ["identity"])
    ):
        raise FeedError(415, "UNSUPPORTED_MEDIA_TYPE")
    length = None
    if lengths:
        if len(lengths) != 1 or not _UINT.fullmatch(lengths[0]):
            raise FeedError(400, "INVALID_REQUEST")
        length = int(lengths[0])
        if length > _MAX_BODY:
            raise FeedError(413, "BODY_TOO_LARGE")
    received = bytearray()
    try:
        async with asyncio.timeout(_TIMEOUT):
            async for chunk in request.stream():
                if len(received) + len(chunk) > _MAX_BODY:
                    raise FeedError(413, "BODY_TOO_LARGE")
                received.extend(chunk)
    except (TimeoutError, ClientDisconnect) as error:
        raise FeedError(408, "BODY_INCOMPLETE") from error
    if length is not None and len(received) != length:
        raise FeedError(400, "INVALID_REQUEST")
    try:
        return decode_json(bytes(received))
    except (ValueError, RecursionError) as error:
        raise FeedError(400, "INVALID_REQUEST") from error


def create_app(
    database: DatabaseSettings | None = None,
    *,
    token: str | None = None,
    signing_key: str | None = None,
    consumer: str | None = None,
) -> FastAPI:
    db = database or DatabaseSettings()
    if db.user != "buddy_learning_feed" or not db.password or not db.password.get_secret_value():
        raise ValueError("learning feed requires its dedicated PostgreSQL identity")
    credential = token if token is not None else os.getenv("BUDDY_LEARNING_TOKEN", "")
    # The response-signing key is never sent: a party holding only the bearer
    # token (for example an observer of the plaintext fixture wire) cannot sign.
    key = signing_key if signing_key is not None else os.getenv("BUDDY_LEARNING_SIGNING_KEY", "")
    identity = consumer if consumer is not None else os.getenv("BUDDY_LEARNING_CONSUMER", "")
    if not _TOKEN.fullmatch(credential) or identity != _CONSUMER:
        raise ValueError("invalid learning feed configuration")
    require_link_secrets(credential, key)
    engine = create_async_engine(
        db.url(),
        connect_args={
            "connect_timeout": _TIMEOUT,
            "options": "-c statement_timeout=1500 -c lock_timeout=1000",
        },
        pool_size=2,
        max_overflow=0,
        pool_timeout=_TIMEOUT,
        pool_pre_ping=True,
        hide_parameters=True,
    )
    feed = Feed(engine, identity)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="Private synthetic learner feed",
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )

    def respond(request: Request, body: bytes, status: int = 200) -> Response:
        headers = {"Cache-Control": "no-store"}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        nonce = getattr(request.state, "feed_nonce", None)
        if isinstance(nonce, str):
            headers["X-Buddy-Feed-Signature"] = feed_signature(key, nonce, status, body)
        return Response(body, status_code=status, media_type="application/json", headers=headers)

    def authorize(request: Request) -> None:
        auth = request.headers.getlist("authorization")
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not compare_digest(auth[0], f"Bearer {credential}")
        ):
            raise FeedError(401, "UNAUTHENTICATED")
        nonce = request.headers.getlist("x-buddy-feed-nonce")
        if nonce:
            if len(nonce) != 1 or not _NONCE.fullmatch(nonce[0]):
                raise FeedError(400, "INVALID_REQUEST")
            request.state.feed_nonce = nonce[0]

    @app.exception_handler(FeedError)
    async def feed_error(request: Request, error: FeedError) -> Response:
        if error.status == 503:
            _LOG.warning("learning_feed_payload_rejected")
        return respond(request, canonical({"error": error.code}), error.status)

    @app.exception_handler(HTTPException)
    async def route_error(request: Request, error: HTTPException) -> Response:
        if error.status_code == 405:
            response = respond(request, canonical({"error": "METHOD_NOT_ALLOWED"}), 405)
            if error.headers and "Allow" in error.headers:
                response.headers["Allow"] = error.headers["Allow"]
            return response
        return respond(request, canonical({"error": "NOT_FOUND"}), 404)

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(TimeoutError)
    async def unavailable(request: Request, _: Exception) -> Response:
        # No exception text: a database diagnostic may contain sensitive values.
        _LOG.warning("learning_feed_unavailable")
        return respond(request, canonical({"error": "FEED_UNAVAILABLE"}), 503)

    @app.get(STREAMS)
    async def streams(request: Request) -> Response:
        authorize(request)
        query = _query(request, {"after", "limit"})
        after = _stream(query["after"]) if "after" in query else ""
        limit = _number(query.get("limit", "50"), lower=1, upper=100)
        async with asyncio.timeout(_TIMEOUT):
            return respond(request, await feed.streams(after, limit))

    @app.get(f"{STREAMS}/{{stream_id}}/events")
    async def events(request: Request, stream_id: str) -> Response:
        authorize(request)
        query = _query(request, {"after_seq", "limit", "last_event_id", "last_event_digest"})
        stream = _stream(stream_id)
        after = _number(query.get("after_seq", ""), lower=0, upper=MAX_SEQ)
        limit = _number(query.get("limit", "50"), lower=1, upper=100)
        validate_pull(
            {"schema_version": 2, "stream_id": stream, "after_seq": after, "limit": limit}
        )
        # Optional for older learners: the identity already applied at after_seq.
        last = None
        if "last_event_id" in query or "last_event_digest" in query:
            last = query.get("last_event_id", ""), query.get("last_event_digest", "")
            if after == 0 or not _EVENT.fullmatch(last[0]) or not _DIGEST.fullmatch(last[1]):
                raise FeedError(400, "INVALID_REQUEST")
        async with asyncio.timeout(_TIMEOUT):
            return respond(request, await feed.page(stream, after, limit, last))

    @app.post(f"{STREAMS}/{{stream_id}}/ack")
    async def acknowledge(request: Request, stream_id: str) -> Response:
        authorize(request)
        _query(request, set())
        stream = _stream(stream_id)
        raw = await _json_body(request)
        try:
            ack = validate_ack(raw)
        except ValueError as error:
            raise FeedError(400, "INVALID_REQUEST") from error
        if ack["consumer_id"] != identity or ack["stream_id"] != stream:
            raise FeedError(403, "ACK_SCOPE_MISMATCH")
        async with asyncio.timeout(_TIMEOUT):
            body = await feed.ack(
                stream,
                ack["through_seq"],
                ack["last_event_id"],
                ack["last_event_digest"],
                canonical(ack),
            )
        return respond(request, body)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the private local learner feed.")
    parser.add_argument("--check", required=True, action="store_true")
    parser.parse_args()
    token = os.getenv("BUDDY_LEARNING_TOKEN", "")
    if not _TOKEN.fullmatch(token):
        raise SystemExit(1)
    try:
        # With listener TLS the token is sent only after the pinned certificate matches.
        connection = loopback_connection(PORT, listener_tls_files("CHILD_FEED"), _TIMEOUT)
    except (OSError, ValueError):
        raise SystemExit(1) from None
    try:
        connection.request(
            "GET", f"{STREAMS}?limit=1", headers={"Authorization": f"Bearer {token}"}
        )
        with connection.getresponse() as result:
            if result.status != 200:
                raise SystemExit(1)
    except OSError:
        raise SystemExit(1) from None
    finally:
        connection.close()


if __name__ == "__main__":
    main()
