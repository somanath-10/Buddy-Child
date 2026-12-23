"""Allowlisted OpenTelemetry instrumentation with an in-process bounded exporter."""

import json
import logging
import math
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from threading import Lock
from typing import Literal
from uuid import UUID

from opentelemetry import trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Histogram, InMemoryMetricReader, Sum
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased

LOG = logging.getLogger("uvicorn.error")
ROUTE_GROUPS = frozenset(
    {
        "health",
        "identity",
        "inbox",
        "conversation",
        "goals",
        "questions",
        "actions",
        "artifacts",
        "notifications",
        "audit",
        "learning",
        "memory",
        "source",
        "unknown",
    }
)
RESULTS = frozenset({"1xx", "2xx", "3xx", "4xx", "5xx"})
SPANS = frozenset({"gateway.request", "gateway.dispatch", "gateway.readiness"})
STAGES = frozenset({"gateway"})

# Populate fixed labels from registered route templates, never from the URL path,
# request body, query, cookies, exception strings, project, actor or other IDs.
_TEMPLATE_GROUPS = {
    "/health/": "health",
    "/api/v1/me": "identity",
    "/api/v1/projects": "identity",
    "/api/v1/inbox": "inbox",
    "/api/v1/webhooks": "inbox",
    "/api/v1/suggestions": "inbox",
    "/api/v1/conversations": "conversation",
    "/api/v1/intent-drafts": "conversation",
    "/api/v1/goals": "goals",
    "/api/v1/goal-commit-options": "goals",
    "/api/v1/questions": "questions",
    "/api/v1/actions": "actions",
    "/api/v1/artifacts": "artifacts",
    "/api/v1/notifications": "notifications",
    "/api/v1/audit": "audit",
}
# Sub-resources that belong to another group than their parent template.
_PROJECT_CHILDREN = {
    "facts": "memory",
    "context": "memory",
    "source": "source",
    "issues": "source",
    "pulls": "source",
}
_GOAL_CHILDREN = {
    "artifacts": "artifacts",
    "actions": "actions",
    "questions": "questions",
    "learning": "learning",
    "learning-summary": "learning",
}
_BOUNDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0, 8.0)


def route_group(template: object) -> str:
    if type(template) is not str:
        return "unknown"
    parts = template.split("/")
    if len(parts) > 5 and parts[:3] == ["", "api", "v1"]:
        if parts[3] == "projects":
            # An unlisted project sub-resource is not an identity route.
            return _PROJECT_CHILDREN.get(parts[5], "unknown")
        if parts[3] == "goals" and parts[5] in _GOAL_CHILDREN:
            return _GOAL_CHILDREN[parts[5]]
    for prefix, value in _TEMPLATE_GROUPS.items():
        if template == prefix or template.startswith(prefix.rstrip("/") + "/"):
            return value
    return "unknown"


def _request_id(value: object) -> str | None:
    if type(value) is not str:
        return None
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return value if str(parsed) == value and parsed.version == 4 else None


def _labels(attrs: Mapping[str, object]) -> str | None:
    if set(attrs) != {"operation", "result"}:
        return None
    operation, result = attrs["operation"], attrs["result"]
    if type(operation) is not str or operation not in ROUTE_GROUPS:
        return None
    if type(result) is not str or result not in RESULTS:
        return None
    return f'operation="{operation}",result="{result}"'


def _status_group(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status < 600 else "5xx"


class LocalSpans(SpanExporter):
    """Keep a short safe diagnostic window. Never write to a remote exporter."""

    def __init__(self, size: int = 96) -> None:
        self._rows: deque[dict[str, str]] = deque(maxlen=max(1, min(size, 256)))
        self._lock = Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        safe: list[dict[str, str]] = []
        for span in spans:
            context = span.get_span_context()
            if not context or not context.is_valid or span.name not in SPANS:
                continue
            attrs = span.attributes or {}
            request_id = _request_id(attrs.get("buddy.request_id"))
            if request_id is None:
                continue
            row = {
                "event": "otel_span",
                "span": span.name,
                "trace_id": f"{context.trace_id:032x}",
                "span_id": f"{context.span_id:016x}",
                "request_id": request_id,
            }
            if span.start_time is not None and span.end_time is not None:
                row["duration_us"] = str(max(0, (span.end_time - span.start_time) // 1_000))
            if span.parent and span.parent.is_valid and span.parent.trace_id == context.trace_id:
                row["parent_span_id"] = f"{span.parent.span_id:016x}"
            operation, result = attrs.get("buddy.operation"), attrs.get("buddy.result")
            if type(operation) is str and operation in ROUTE_GROUPS:
                row["operation"] = operation
            if type(result) is str and result in RESULTS:
                row["result"] = result
            safe.append(row)
        with self._lock:
            self._rows.extend(safe)
        return SpanExportResult.SUCCESS

    def snapshot(self) -> tuple[dict[str, str], ...]:
        with self._lock:
            return tuple(dict(row) for row in self._rows)


class FleetTelemetry:
    """Own the SDK instances (no global provider mutation or automatic exporters)."""

    def __init__(self, *, sample_rate: float = 0.05, service: Literal["gateway"] = "gateway"):
        if not math.isfinite(sample_rate) or not 0 <= sample_rate <= 1 or service not in STAGES:
            raise ValueError("INVALID_TELEMETRY_CONFIGURATION")
        resource = Resource({"service.name": f"buddy-{service}"})
        self.spans = LocalSpans()
        self.traces = TracerProvider(
            resource=resource, sampler=TraceIdRatioBased(sample_rate), shutdown_on_exit=False
        )
        self.traces.add_span_processor(SimpleSpanProcessor(self.spans))
        self.tracer = self.traces.get_tracer("buddy.explicit")
        self.reader = InMemoryMetricReader()
        self.meters = MeterProvider(
            resource=resource,
            metric_readers=(self.reader,),
            views=(
                View(
                    instrument_name="buddy_http_request_duration_seconds",
                    aggregation=ExplicitBucketHistogramAggregation(
                        boundaries=_BOUNDS, record_min_max=False
                    ),
                ),
            ),
            shutdown_on_exit=False,
        )
        meter = self.meters.get_meter("buddy.explicit")
        self._requests = meter.create_counter("buddy_http_requests")
        self._duration = meter.create_histogram("buddy_http_request_duration_seconds", unit="s")

    @contextmanager
    def span(self, kind: str, request_id: str) -> Iterator[trace.Span]:
        if kind not in SPANS or _request_id(request_id) is None:
            raise ValueError("INVALID_TELEMETRY_SPAN")
        with self.tracer.start_as_current_span(
            kind,
            attributes={"buddy.request_id": request_id},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield span

    def request(
        self, span: trace.Span, request_id: str, route: str, status: int, seconds: float
    ) -> None:
        if _request_id(request_id) is None or not math.isfinite(seconds) or seconds < 0:
            return
        route = route if route in ROUTE_GROUPS else "unknown"
        result = _status_group(status)
        attributes = {"operation": route, "result": result}
        self._requests.add(1, attributes)
        self._duration.record(seconds, attributes)
        span.set_attribute("buddy.operation", route)
        span.set_attribute("buddy.result", result)
        context = span.get_span_context()
        if context.is_valid and (context.trace_flags.sampled or result == "5xx"):
            # Never hand arbitrary values to a formatter or include traceback/exception.
            LOG.info(
                json.dumps(
                    {
                        "event": "request_complete",
                        "request_id": request_id,
                        "trace_id": f"{context.trace_id:032x}",
                        "operation": route,
                        "result": result,
                    },
                    separators=(",", ":"),
                )
            )

    def prometheus(self) -> str:
        data = self.reader.get_metrics_data()
        lines = [
            "# HELP buddy_telemetry_up Local gateway telemetry is available.",
            "# TYPE buddy_telemetry_up gauge",
            "buddy_telemetry_up 1",
        ]
        if data is None:
            return "\n".join(lines) + "\n"
        emitted: set[str] = set()
        for resource in data.resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    name = metric.name
                    if name in emitted:
                        continue
                    emitted.add(name)
                    if name == "buddy_http_requests" and isinstance(metric.data, Sum):
                        lines.extend(
                            (
                                "# HELP buddy_http_requests_total Requests by closed operation and response class.",
                                "# TYPE buddy_http_requests_total counter",
                            )
                        )
                        for point in metric.data.data_points:
                            label = _labels(point.attributes or {})
                            if label is not None:
                                lines.append(f"buddy_http_requests_total{{{label}}} {point.value}")
                    elif name == "buddy_http_request_duration_seconds" and isinstance(
                        metric.data, Histogram
                    ):
                        lines.extend(
                            (
                                f"# HELP {name} Observed gateway request duration in seconds.",
                                f"# TYPE {name} histogram",
                            )
                        )
                        for bucket in metric.data.data_points:
                            label = _labels(bucket.attributes or {})
                            if label is None or tuple(bucket.explicit_bounds) != _BOUNDS:
                                continue
                            for i, bound in enumerate((*_BOUNDS, "+Inf")):
                                count = sum(bucket.bucket_counts[: i + 1])
                                lines.append(f'{name}_bucket{{{label},le="{bound}"}} {count}')
                            lines.append(f"{name}_sum{{{label}}} {bucket.sum}")
                            lines.append(f"{name}_count{{{label}}} {bucket.count}")
        return "\n".join(lines) + "\n"

    def close(self) -> None:
        self.meters.shutdown()
        self.traces.shutdown()
