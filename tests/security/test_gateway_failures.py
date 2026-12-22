"""Database failures: retry advice, redacted logs and the trusted proxy rate-limit key."""

import json
import logging
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, InvalidRequestError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.requests import Request
from test_conversation_gate import make_phase

from buddy.gateway.app import create_app
from buddy.gateway.failures import is_transient
from buddy.gateway.limits import source_key
from buddy.gateway.settings import Settings
from buddy.goals.repository import GoalsRepository

pytestmark = [pytest.mark.security, pytest.mark.gate("P01-T04")]


def wrapped(sqlstate, kind=DBAPIError):
    cause = psycopg.Error("secret detail")
    cause.sqlstate = sqlstate
    return kind("SELECT secret", {"secret": 1}, cause)


@pytest.mark.unit
def test_only_dependency_states_are_retryable():
    for state in ("08006", "40001", "40P01", "53300", "55P03", "57014", "57P01"):
        assert is_transient(wrapped(state)), state
    for state in ("23505", "23514", "42501", "42P01", "22P05", "28P01", "P0001", "XX000"):
        assert not is_transient(wrapped(state)), state
    assert is_transient(PoolTimeout("pool"))
    assert is_transient(wrapped(None, OperationalError))
    assert not is_transient(wrapped(None)) and not is_transient(InvalidRequestError("misuse"))


@pytest.mark.integration
def test_api_logs_class_and_state_but_never_text(upgraded, monkeypatch, caplog):
    phase = make_phase(upgraded, "head")
    caplog.set_level(logging.INFO)
    marker = "private-marker"
    failure = None

    async def broken(self, *args, **kwargs):
        raise failure

    with TestClient(create_app(phase.settings, phase.gateway)) as client:

        def request():
            caplog.clear()
            response = client.get(
                f"/api/v1/goals/{phase.b}",
                headers=phase.auth("a"),
                params={"project_id": str(phase.a)},
            )
            text = "\n".join(r.message for r in caplog.records if r.name == "uvicorn.error")
            records = [json.loads(line) for line in text.splitlines()]
            assert len(records) == 1 and marker not in caplog.text
            assert records[0]["request_id"] == response.headers["x-request-id"]
            assert records[0]["route"] == "/api/v1/goals/{goal_id}"
            assert str(phase.b) not in text and str(phase.a) not in text
            return response, records[0]

        monkeypatch.setattr(GoalsRepository, "get", broken)
        failure = DBAPIError(marker, {"p": marker}, psycopg.errors.UniqueViolation(marker))
        response, log = request()
        assert response.status_code == 500 and response.json()["code"] == "INTERNAL_ERROR"
        assert response.json()["retryable"] is False
        assert (log["event"], log["error"], log["sqlstate"]) == (
            "database_error",
            "UniqueViolation",
            "23505",
        )
        failure = DBAPIError(marker, {"p": marker}, psycopg.errors.QueryCanceled(marker))
        response, log = request()
        assert response.status_code == 503 and response.json()["retryable"] is True
        assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE" and log["sqlstate"] == "57014"
        failure = LookupError(marker)
        response, log = request()
        assert response.status_code == 500 and response.json()["retryable"] is False
        assert (log["event"], log["error"], log["sqlstate"]) == (
            "request_error",
            "LookupError",
            None,
        )


def _request(peer, *names):
    return Request(
        {
            "type": "http",
            "client": (peer, 1),
            "headers": [(b"x-real-ip", name.encode()) for name in names],
        }
    )


@pytest.mark.unit
def test_real_ip_needs_a_configured_peer_and_one_valid_value():
    proxies = Settings(env="test", trusted_proxy_networks="172.20.0.0/24, fd00::/64").proxy_networks
    assert Settings(env="test").proxy_networks == ()
    assert source_key(_request("172.20.0.2", "203.0.113.9"), ()) == "172.20.0.2"
    assert source_key(_request("172.20.0.2", "203.0.113.9"), proxies) == "203.0.113.9"
    assert source_key(_request("::ffff:172.20.0.2", "203.0.113.9"), proxies) == "203.0.113.9"
    assert source_key(_request("fd00::2", "2001:db8::1"), proxies) == source_key(
        _request("fd00::2", "2001:db8::2"), proxies
    )
    # A whole /48 is 256 buckets, far too few to fill the bounded table.
    assert (
        len(
            {source_key(_request("fd00::2", f"2001:db8:0:{n:x}::1"), proxies) for n in range(65536)}
        )
        == 256
    )
    assert source_key(_request("198.51.100.1", "203.0.113.9"), proxies) == "198.51.100.1"
    for names in ((), ("a", "b"), ("203.0.113.9", "203.0.113.9"), ("not-an-ip",), ("fe80::1%e0",)):
        assert source_key(_request("172.20.0.2", *names), proxies) == "172.20.0.2"
    assert source_key(SimpleNamespace(client=None), proxies) == "unknown"
    for invalid in ("0.0.0.0/0", "10.0.0.0/8", "::/0", "172.20.0.1/24", "proxy"):
        with pytest.raises(ValidationError):
            Settings(env="test", trusted_proxy_networks=invalid)


@pytest.mark.integration
def test_clients_behind_the_trusted_proxy_have_separate_buckets(upgraded):
    phase = make_phase(upgraded, "head")

    def codes(networks):
        settings = phase.settings.model_copy(
            update={"request_limit_per_minute": 2, "trusted_proxy_networks": networks}
        )
        with TestClient(
            create_app(settings, phase.gateway), client=("172.20.0.2", 50000)
        ) as client:

            def call(name, headers):
                return client.get("/api/v1/me", headers={**headers, "X-Real-IP": name}).status_code

            noise = [call("203.0.113.1", {}) for _ in range(3)]
            return noise, call("203.0.113.2", phase.auth("a"))

    assert codes("") == ([401, 401, 429], 429)
    assert codes("172.20.0.0/24") == ([401, 401, 429], 200)
