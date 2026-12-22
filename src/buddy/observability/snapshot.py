"""Read-only aggregate metrics service for an isolated synthetic Docker network."""

import asyncio
import math
import os
import re
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.settings import Settings
from common.database import DatabaseSettings

_PLAIN = frozenset(
    {
        "buddy_monitor_goal_queue_depth",
        "buddy_monitor_goal_queue_oldest_seconds",
        "buddy_monitor_goal_wall_p95_seconds_1h",
        "buddy_monitor_oldest_running_heartbeat_seconds",
        "buddy_monitor_sandbox_active_leases",
        "buddy_monitor_sandbox_deadline_overruns_1h",
        "buddy_monitor_approval_waiting",
        "buddy_monitor_approval_oldest_seconds",
        "buddy_monitor_action_unresolved",
        "buddy_monitor_action_unresolved_oldest_seconds",
        "buddy_monitor_workflow_outbox_pending",
        "buddy_monitor_workflow_outbox_failed",
        "buddy_monitor_notifier_p0_pending",
        "buddy_monitor_notifier_p0_oldest_seconds",
        "buddy_monitor_feed_max_ack_lag_events",
        "buddy_monitor_feed_unenrolled_streams",
        "buddy_monitor_shadow_p95_seconds_1h",
        "buddy_monitor_shadow_eligible_ratio_1h",
    }
)
_GROUPED = {
    "buddy_monitor_goals": (
        "state",
        frozenset(
            {
                "committed",
                "planning",
                "running",
                "verifying",
                "waiting_owner",
                "cancel_requested",
                "uncertain",
                "requires_review",
                "completed",
                "failed",
                "partial",
                "cancelled",
            }
        ),
    ),
    "buddy_monitor_activity_attempts_1h": (
        "state",
        frozenset(
            {"running", "completed", "failed", "retry_wait", "cancelled", "superseded", "reused"}
        ),
    ),
    "buddy_monitor_model_tokens_1h": ("direction", frozenset({"input", "output"})),
    "buddy_monitor_model_cost_minor_usd_1h": ("disposition", frozenset({"reserved", "settled"})),
    "buddy_monitor_policy_decisions_1h": (
        "decision",
        frozenset({"deny", "allow", "needs_approval"}),
    ),
    "buddy_monitor_feed_requests": ("state", frozenset({"pending", "quarantined"})),
    "buddy_monitor_shadow_observations_1h": (
        "result",
        frozenset({"advice", "abstain", "timeout", "unavailable", "invalid", "circuit_open"}),
    ),
}
_HELP = {
    "goals": "Committed fixture goal records by authoritative status.",
    "goal_queue_depth": "Committed or planning fixture goals.",
    "goal_queue_oldest_seconds": "Oldest committed or planning goal age in seconds.",
    "goal_wall_p95_seconds_1h": "P95 terminal goal wall duration in the past hour, including owner wait.",
    "activity_attempts_1h": "Durable task attempts started in the past hour, by current status.",
    "oldest_running_heartbeat_seconds": "Oldest heartbeat of a running task attempt in seconds.",
    "sandbox_active_leases": "Running task attempts with a pinned sandbox specification.",
    "sandbox_deadline_overruns_1h": "Unsuccessful sandbox attempts ending after their pinned deadline.",
    "model_tokens_1h": "Recorded fixture model tokens in the past hour.",
    "model_cost_minor_usd_1h": "Fixture model accounting in USD minor units in the past hour.",
    "policy_decisions_1h": "Policy decisions recorded in the past hour.",
    "approval_waiting": "Unexpired proposals awaiting exact approval.",
    "approval_oldest_seconds": "Oldest unexpired pending approval age in seconds.",
    "action_unresolved": "Unresolved or manual-review protected effects.",
    "action_unresolved_oldest_seconds": "Oldest unresolved fenced attempt age in seconds.",
    "workflow_outbox_pending": "Relay commands still inside ordinary delivery retries.",
    "workflow_outbox_failed": "Undelivered relay commands stopped by an exhausted budget, conflict or rejection.",
    "notifier_p0_pending": "Pending, dispatching or retrying fake P0 deliveries.",
    "notifier_p0_oldest_seconds": "Oldest pending fake P0 delivery age in seconds.",
    "feed_max_ack_lag_events": "Maximum committed sequence minus acknowledgement across enrolled streams.",
    "feed_unenrolled_streams": "Learning streams no learner consumer has been enrolled to read.",
    "feed_requests": "Pending or quarantined experience requests.",
    "shadow_observations_1h": "Recorded L0 observations in the past hour.",
    "shadow_p95_seconds_1h": "P95 L0 observation latency in the past hour.",
    "shadow_eligible_ratio_1h": "Share of L0 observations eligible for prospective evaluation in the past hour.",
}
_MAX_ROWS = len(_PLAIN) + sum(len(labels) for _, labels in _GROUPED.values())
TEXT = "text/plain; version=0.0.4"


def exposition(rows: Iterable[tuple[object, object, object]]) -> str:
    found: dict[str, list[tuple[str, float]]] = {}
    seen: set[tuple[str, str]] = set()
    for index, (metric, label, value) in enumerate(rows):
        if index >= _MAX_ROWS or type(metric) is not str or type(label) is not str:
            raise ValueError("INVALID_MONITOR_PROJECTION")
        if metric in _PLAIN and label == "":
            braces = ""
        elif metric in _GROUPED and label in _GROUPED[metric][1]:
            braces = f'{{{_GROUPED[metric][0]}="{label}"}}'
        else:
            raise ValueError("INVALID_MONITOR_PROJECTION")
        if (metric, label) in seen:
            raise ValueError("INVALID_MONITOR_PROJECTION")
        seen.add((metric, label))
        if value is None:
            # A percentile with no observations is intentionally absent, not zero.
            continue
        if (
            (type(value) is not int and type(value) is not float)
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError("INVALID_MONITOR_PROJECTION")
        found.setdefault(metric, []).append((braces, float(value)))
    lines = [
        "# HELP buddy_monitor_snapshot_up The read-only fixture projection succeeded.",
        "# TYPE buddy_monitor_snapshot_up gauge",
        "buddy_monitor_snapshot_up 1",
    ]
    for metric, points in sorted(found.items()):
        lines.append(f"# HELP {metric} {_HELP[metric.removeprefix('buddy_monitor_')]}")
        lines.append(f"# TYPE {metric} gauge")
        lines.extend(f"{metric}{label} {value:g}" for label, value in sorted(points))
    return "\n".join(lines) + "\n"


def create_app(database: DatabaseSettings | None = None) -> FastAPI:
    settings = Settings()
    db = database or DatabaseSettings()
    if (
        os.getenv("BUDDY_LOCAL_OBSERVABILITY") != "1"
        or settings.env not in {"dev", "test"}
        or db.user != "buddy_monitor_reader"
        or db.host not in {"127.0.0.1", "db"}
        or not re.fullmatch(r"buddy_(?:dev|test_[0-9a-f]+)", db.name)
        or db.password is None
        or len(db.password.get_secret_value()) < 32
    ):
        raise ValueError("LOCAL_FLEET_MONITOR_IDENTITY_REQUIRED")
    engine = create_async_engine(
        db.url(),
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.5,
        hide_parameters=True,
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=650 -c default_transaction_read_only=on",
        },
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/metrics")
    async def metrics() -> Response:
        try:
            async with asyncio.timeout(2), engine.connect() as conn:
                rows = (await conn.execute(text("SELECT * FROM observability.fleet()"))).all()
            content = exposition((row[0], row[1], row[2]) for row in rows)
        except (SQLAlchemyError, TimeoutError, ValueError):
            return Response(
                "buddy_monitor_snapshot_up 0\n",
                status_code=503,
                media_type=TEXT,
                headers={"Cache-Control": "no-store"},
            )
        return Response(content, media_type=TEXT, headers={"Cache-Control": "no-store"})

    return app
