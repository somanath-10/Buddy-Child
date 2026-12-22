"""Private P10 advice endpoint; one scoped read-only snapshot query, no commands."""

import asyncio
import logging
import re
from collections.abc import Callable
from datetime import datetime
from hmac import compare_digest
from secrets import token_hex
from typing import Any, Literal

import psycopg
from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from child_ai.engine.rank import rank_advice
from child_ai.settings import (
    DatabaseParameters,
    database_parameters,
    require_learner_l0,
    required_secret,
)
from child_ai.snapshots import load_active
from common.advice import validate_advice, validate_request
from common.advice_auth import (
    ADVICE_PATH,
    AVAILABLE_HEADER,
    MAX_ADVICE_REQUEST,
    MAX_ADVICE_RESPONSE,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    advice_signature,
    utc_time,
)
from common.experience import canonical
from common.feed_auth import require_link_secrets
from common.strict_json import decode_json

_LOG = logging.getLogger(__name__)
_TOKEN = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_READER = "child_advice_reader"

type AdviceLookup = Callable[[dict[str, Any]], tuple[dict[str, Any], datetime]]


def _empty(
    request: dict[str, Any],
    reason: Literal["unavailable", "stale"],
    version: str,
    data_as_of: datetime,
    watermarks: list[dict[str, object]],
) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "context_id": request["context_id"],
        "advice_id": f"advice_{token_hex(16)}",
        "learner_version": version,
        "data_as_of": utc_time(data_as_of),
        "watermarks": watermarks,
        "mode": "L0",
        "abstain": True,
        "reason": reason,
        "ranked": [],
    }


def _lookup(database: DatabaseParameters, password: str) -> AdviceLookup:
    def read(request: dict[str, Any]) -> tuple[dict[str, Any], datetime]:
        as_of = datetime.fromisoformat(request["as_of"])
        # Only this role ever runs the API. It owns no tables and cannot read event payloads.
        with psycopg.connect(
            **database,
            user=_READER,
            password=password,
            autocommit=True,
            options="-c default_transaction_read_only=on -c statement_timeout=150 -c lock_timeout=75",
        ) as conn:
            snapshot = load_active(conn, as_of=as_of)
            if snapshot is None:
                latest = load_active(conn)
                if latest is None:
                    # An empty signed response is still timestamped by the
                    # learner DB, not by a potentially skewed app host.
                    tick = conn.execute("SELECT clock_timestamp()").fetchone()
                    if tick is None or not isinstance(tick[0], datetime):
                        raise RuntimeError("unavailable learner clock")
                    now = tick[0]
                    return _empty(request, "unavailable", "beta_v1_unavailable", now, []), now
                # The active model was cut or published after the requested decision
                # instant: nothing was available then. That is not stale data (an old
                # model is reported "stale" by the ranker's age limit).
                marks = [dict(wm) for wm in latest.watermarks]
                return (
                    _empty(
                        request, "unavailable", latest.learner_version, latest.data_as_of, marks
                    ),
                    latest.available_at,
                )
            # load_active(as_of=...) only returns a model whose data cutoff and
            # availability are both at or before the decision instant.
            marks = [dict(wm) for wm in snapshot.watermarks]
            result = rank_advice(
                request,
                rows=snapshot.rows,
                version=snapshot.learner_version,
                data_as_of=utc_time(snapshot.data_as_of),
                watermarks=marks,
                strategy_catalog_version=snapshot.strategy_catalog_version,
            )
            return result, snapshot.available_at

    return read


class _Rejected(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


async def _body(request: Request) -> object:
    content = request.headers.getlist("content-type")
    if (
        len(content) != 1
        or content[0].partition(";")[0].strip().lower() != "application/json"
        or request.headers.getlist("content-encoding") not in ([], ["identity"])
    ):
        raise _Rejected(415, "UNSUPPORTED_MEDIA_TYPE")
    length = request.headers.getlist("content-length")
    if length:
        if len(length) != 1 or not re.fullmatch(r"[0-9]{1,10}", length[0]):
            raise _Rejected(400, "INVALID_ADVICE_REQUEST")
        if int(length[0]) > MAX_ADVICE_REQUEST:
            raise _Rejected(413, "ADVICE_REQUEST_TOO_LARGE")
    raw = bytearray()
    try:
        async with asyncio.timeout(0.2):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_ADVICE_REQUEST:
                    raise _Rejected(413, "ADVICE_REQUEST_TOO_LARGE")
                raw.extend(chunk)
    except (TimeoutError, ClientDisconnect) as error:
        raise _Rejected(408, "ADVICE_REQUEST_INCOMPLETE") from error
    if length and len(raw) != int(length[0]):
        raise _Rejected(400, "INVALID_ADVICE_REQUEST")
    try:
        return decode_json(bytes(raw))
    except (ValueError, RecursionError) as error:
        raise _Rejected(400, "INVALID_ADVICE_REQUEST") from error


def create_app(
    *,
    token: str | None = None,
    signing_key: str | None = None,
    lookup: AdviceLookup | None = None,
) -> FastAPI:
    require_learner_l0()
    credential = token if token is not None else required_secret("CHILD_ADVICE_TOKEN")
    # Responses are signed with a separate key that never crosses the wire.
    key = signing_key if signing_key is not None else required_secret("CHILD_ADVICE_SIGNING_KEY")
    if not _TOKEN.fullmatch(credential):
        raise ValueError("invalid private advice configuration")
    require_link_secrets(credential, key)
    if lookup is None:
        lookup = _lookup(database_parameters(), required_secret("CHILD_ADVICE_DB_PASSWORD"))
    read = lookup
    capacity = asyncio.Semaphore(2)
    app = FastAPI(
        docs_url=None,
        openapi_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )

    def failed(status: int, code: str) -> Response:
        headers = {"Cache-Control": "no-store"}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return Response(
            canonical({"error": code}),
            status_code=status,
            media_type="application/json",
            headers=headers,
        )

    @app.post(ADVICE_PATH)
    async def rank(request: Request) -> Response:
        auth = request.headers.getlist("authorization")
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not compare_digest(auth[0], f"Bearer {credential}")
        ):
            return failed(401, "UNAUTHENTICATED")
        nonces = request.headers.getlist(NONCE_HEADER)
        if request.scope["query_string"] or len(nonces) != 1 or not _NONCE.fullmatch(nonces[0]):
            return failed(400, "INVALID_ADVICE_REQUEST")
        try:
            context = validate_request(await _body(request))
        except _Rejected as error:
            return failed(error.status, error.code)
        except (ValueError, RecursionError):
            return failed(400, "INVALID_ADVICE_REQUEST")
        if capacity.locked():
            return failed(503, "ADVICE_UNAVAILABLE")
        async with capacity:
            try:
                result, available = await run_in_threadpool(read, context)
                body = canonical(validate_advice(result, context))
                when = utc_time(available)
                if len(body) > MAX_ADVICE_RESPONSE:
                    raise ValueError
            except (psycopg.Error, OSError, ValueError, RuntimeError):
                _LOG.warning("advice_lookup_unavailable")
                return failed(503, "ADVICE_UNAVAILABLE")
        return Response(
            body,
            media_type="application/json",
            headers={
                "Cache-Control": "no-store",
                AVAILABLE_HEADER: when,
                SIGNATURE_HEADER: advice_signature(key, nonces[0], 200, when, body),
            },
        )

    return app
