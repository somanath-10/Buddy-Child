"""P13-T02: correlated SDK telemetry and a separately scoped fleet projection."""

import json
import logging
import re
import secrets
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr

from buddy.gateway.app import create_app
from buddy.gateway.openapi import current_fixture_openapi
from buddy.observability.runtime import FleetTelemetry, route_group
from buddy.observability.snapshot import create_app as create_monitor
from buddy.observability.snapshot import exposition


@pytest.mark.gate("P13-T02")
@pytest.mark.unit
@pytest.mark.security
def test_monitor_exposition_rejects_payload_labels_duplicates_and_unbounded_values():
    assert route_group(None) == "unknown"
    assert route_group("/api/v1/goals/{goal_id}") == "goals"
    assert route_group("/api/v1/notifications-lookalike") == "unknown"
    for template, group in {
        "/api/v1/projects": "identity",
        "/api/v1/projects/{project_id}/facts/{fact_id}": "memory",
        "/api/v1/projects/{project_id}/facts/cleanup": "memory",
        "/api/v1/projects/{project_id}/context": "memory",
        "/api/v1/projects/{project_id}/source/tree": "source",
        "/api/v1/projects/{project_id}/issues/{number}": "source",
        "/api/v1/projects/{project_id}/pulls/{number}": "source",
        "/api/v1/projects/{project_id}/unlisted": "unknown",
        "/api/v1/goals/{goal_id}/artifacts": "artifacts",
        "/api/v1/goals/{goal_id}/actions": "actions",
        "/api/v1/goals/{goal_id}/questions": "questions",
        "/api/v1/goals/{goal_id}/learning-summary": "learning",
        "/api/v1/goals/{goal_id}/tasks": "goals",
        "/api/v1/goal-commit-options": "goals",
        "/health/ready": "health",
    }.items():
        assert route_group(template) == group, template
    # Every registered API route has a group of its own.
    assert "unknown" not in {route_group(path) for path in current_fixture_openapi()["paths"]}
    assert exposition([("buddy_monitor_goal_wall_p95_seconds_1h", "", None)]) == (
        "# HELP buddy_monitor_snapshot_up The read-only fixture projection succeeded.\n"
        "# TYPE buddy_monitor_snapshot_up gauge\nbuddy_monitor_snapshot_up 1\n"
    )
    for bad in (
        [("buddy_monitor_goals", "publisher-secret-value", 2)],
        [("untrusted", "", 1)],
        [("buddy_monitor_goal_queue_depth", "", True)],
        [("buddy_monitor_goal_queue_depth", "", float("nan"))],
        [("buddy_monitor_goal_queue_depth", "", -1)],
        [("buddy_monitor_goal_queue_depth", "", 2), ("buddy_monitor_goal_queue_depth", "", 3)],
    ):
        with pytest.raises(ValueError, match="INVALID_MONITOR_PROJECTION"):
            exposition(bad)


@pytest.mark.gate("P13-T02")
@pytest.mark.integration
@pytest.mark.security
def test_real_gateway_otel_trace_matches_trusted_request_and_redacts(
    github_database, caplog, record_property
):
    db = github_database
    t = FleetTelemetry(sample_rate=1)
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    secret = "synthetic-p13-redaction-canary"
    hostile_trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    authorized = workflow_auth(db)
    ids = []
    with TestClient(create_app(db.settings, db.gateway, telemetry=t)) as client:
        assert "/internal/metrics" not in client.app.openapi()["paths"]
        for _ in range(16):
            response = client.get(
                "/api/v1/goals/" + str(uuid4()),
                params={"project_id": str(db.project_a), "owner_context": secret},
                headers={**authorized, "Traceparent": hostile_trace, "X-Correlation-ID": secret},
            )
            assert response.status_code == 404
            ids.append(response.headers["x-request-id"])
        assert len(set(ids)) == 16
        ready = client.get("/health/ready")
        rid = ready.headers["x-request-id"]
        assert ready.is_success
        report = client.get("/internal/metrics")
        assert report.status_code == 200
        assert 'buddy_http_requests_total{operation="goals",result="4xx"} 16' in report.text
        assert 'buddy_http_requests_total{operation="health",result="2xx"} 1' in report.text
        assert 'le="0.3"' in report.text
        assert (
            len([line for line in report.text.splitlines() if line and not line.startswith("#")])
            == 33
        )
        rows = t.spans.snapshot()
        request = next(
            item for item in rows if item["request_id"] == rid and item["span"] == "gateway.request"
        )
        child = next(
            item
            for item in rows
            if item["request_id"] == rid and item["span"] == "gateway.dispatch"
        )
        assert child["parent_span_id"] == request["span_id"]
        assert request["trace_id"] == child["trace_id"] != "a" * 32
        structured = [
            json.loads(row.message)
            for row in caplog.records
            if row.name == "uvicorn.error" and '"event":"request_complete"' in row.message
        ]
        assert any(
            row["request_id"] == rid and row["trace_id"] == request["trace_id"]
            for row in structured
        )
        published = json.dumps([rows, structured, report.text])
        assert all(
            value not in published
            for value in (secret, hostile_trace, str(db.project_a), *authorized.values())
        )
        assert all(rid not in report.text for rid in ids)
        with t.span("gateway.dispatch", rid) as span:
            span.set_attribute("http.request.body", secret)
            span.add_event(secret, {"body": secret})
        assert secret not in json.dumps(t.spans.snapshot())
        assert len(t.spans.snapshot()) <= 96
        record_property("source", "gateway+scoped PostgreSQL")
        record_property("distinct_requests_same_series", len(ids))
        record_property("trace_parent_match", True)
        record_property("private_text_absent", True)
    with TestClient(create_app(db.settings, db.gateway)) as ordinary:
        assert ordinary.get("/internal/metrics").status_code == 404


@pytest.mark.gate("P13-T02")
@pytest.mark.integration
@pytest.mark.security
def test_fleet_db_projection_is_limited_and_truthful(github_database, monkeypatch, record_property):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0016_monitoring_projection")
    goal = create_workflow_goal(db)
    password = secrets.token_hex(32)
    owner = "buddy_monitor_reader"
    with connect(db.admin) as admin:
        admin.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(owner), sql.Literal(password)
            )
        )
        admin.execute(
            "UPDATE goals.goals SET created_at=created_at-interval '31 seconds' WHERE id=%s",
            (goal,),
        )
    settings = db.admin.model_copy(update={"user": owner, "password": SecretStr(password)})
    with connect(settings, autocommit=True) as monitor:
        rows = monitor.execute("SELECT * FROM observability.fleet()").fetchall()
        assert ("buddy_monitor_goal_queue_depth", "", 1.0) in rows
        report = exposition(rows)
        assert 'buddy_monitor_goals{state="committed"} 1' in report
        assert "buddy_monitor_goal_wall_p95_seconds_1h" not in report
        assert "buddy_monitor_feed_max_ack_lag_events" not in report
        assert str(goal) not in report and str(db.project_a) not in report
        for query in (
            "SELECT id FROM goals.goals",
            "SELECT canonical_json FROM policy.action_proposals",
            "SELECT canonical_json FROM learning.experience_outbox",
            "SELECT advice FROM shadow.observations",
            "DELETE FROM goals.goals",
            "UPDATE policy.settings SET enabled=true",
            "SET ROLE buddy_monitor_owner",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                monitor.execute(query)
    with (
        connect(db.gateway, autocommit=True) as gateway,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        gateway.execute("SELECT * FROM observability.fleet()")
    monkeypatch.setenv("BUDDY_LOCAL_OBSERVABILITY", "1")
    with TestClient(create_monitor(settings)) as monitor_client:
        response = monitor_client.get("/metrics")
        assert response.status_code == 200
        assert re.search(
            r"^buddy_monitor_goal_queue_oldest_seconds (\d+(?:\.\d+)?)$", response.text, re.M
        )
        assert "buddy_monitor_snapshot_up 1" in response.text
        assert "buddy_monitor_goal_queue_depth 1" in response.text
    with TestClient(
        create_monitor(settings.model_copy(update={"password": SecretStr("0" * 32)}))
    ) as unavailable:
        response = unavailable.get("/metrics")
        assert response.status_code == 503 and response.text == "buddy_monitor_snapshot_up 0\n"
    with pytest.raises(ValueError, match="LOCAL_FLEET_MONITOR_IDENTITY_REQUIRED"):
        create_monitor(db.gateway)
    record_property("projection_rows", len(rows))
    record_property("aggregate_queue_depth", 1)
    record_property("failed_scrape_returns_unavailable", True)


@pytest.mark.gate("P13-T02")
@pytest.mark.contract
def test_fleet_dashboard_has_fixed_local_sources_private_overlays_and_actions():
    folder = ROOT / "infrastructure" / "observability"
    dashboard = json.loads((folder / "grafana/dashboards/fleet-signal.json").read_text())
    rows = dashboard["panels"]
    assert dashboard["uid"] == "buddy-fleet-signal"
    assert dashboard["editable"] is False and dashboard["templating"]["list"] == []
    assert len({row["id"] for row in rows}) == len(rows) >= 12
    for panel in rows:
        pos = panel["gridPos"]
        assert 0 < pos["w"] <= 24 and 0 <= pos["x"] < 24 and pos["x"] + pos["w"] <= 24
        for target in panel.get("targets", []):
            assert target["datasource"] == {"type": "prometheus", "uid": "buddy-fleet"}
            assert "label_replace" not in target["expr"] and "instance" not in target["expr"]
    rule_text = (folder / "prometheus/rules.yml").read_text()
    for section in (
        "telemetry-unavailable",
        "unresolved-protected-effect",
        "owner-decision-delay",
        "learning-ack-backlog",
        "goal-admission-delay",
    ):
        assert f"docs/operations/P13-Fleet-Signal.md#{section}" in rule_text
    provision = (folder / "grafana/provisioning/datasources/fleet.yml").read_text()
    assert "http://fleet-prometheus:9090" in provision and "editable: false" in provision
    overlay = (folder / "compose.monitoring.yml").read_text()
    assert (
        "internal: true" in overlay and "127.0.0.1:" in overlay and "pull_policy: never" in overlay
    )
    edge = (ROOT / "infrastructure/proxy/gateway.locations").read_text()
    assert "/internal" not in edge and "return 404" in edge


@pytest.mark.gate("P13-T02")
@pytest.mark.unit
@pytest.mark.security
def test_local_gateway_sdk_window_never_uses_inbound_trace_or_untyped_labels(
    caplog, record_property
):
    from buddy.gateway.settings import Settings
    from common.database import DatabaseSettings

    telemetry = FleetTelemetry(sample_rate=1)
    db = DatabaseSettings(host="127.0.0.1", port=5432, name="unused", user="buddy_gateway")
    canary = "fixture-token-not-for-telemetry"
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(create_app(Settings(dev_fixtures=False), db, telemetry=telemetry)) as client:
        first = client.get("/health/live", headers={"Authorization": "Bearer " + canary})
        assert first.status_code == 200
        request_id = first.headers["x-request-id"]
        (root,) = [row for row in telemetry.spans.snapshot() if row["span"] == "gateway.request"]
        (child,) = [row for row in telemetry.spans.snapshot() if row["span"] == "gateway.dispatch"]
        assert root["request_id"] == child["request_id"] == request_id
        assert root["trace_id"] == child["trace_id"]
        assert child["parent_span_id"] == root["span_id"]
        assert root["operation"] == "health" and root["result"] == "2xx"
        assert any(
            root["trace_id"] in line.message and request_id in line.message
            for line in caplog.records
        )
        for _ in range(120):
            response = client.get(
                "/invalid/" + str(uuid4()) + "?private=" + canary,
                headers={"Traceparent": "00-" + "f" * 32 + "-" + "a" * 16 + "-01"},
            )
            assert response.status_code == 404
        rows = telemetry.spans.snapshot()
        assert len(rows) == 96
        output = client.get("/internal/metrics").text
        assert 'buddy_http_requests_total{operation="health",result="2xx"} 1' in output
        assert 'buddy_http_requests_total{operation="unknown",result="4xx"} 120' in output
        assert canary not in json.dumps(rows) + output + caplog.text and "f" * 32 not in output
        assert request_id not in output
        record_property("sdk_trace_parent_verified", True)
        record_property("bounded_span_window", len(rows))
        record_property("distinct_unknown_paths_one_series", 120)
