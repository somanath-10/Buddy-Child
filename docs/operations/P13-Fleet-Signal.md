# Buddy Fleet Signal

Local synthetic operations only. This is not a production service, and enabling
monitoring does not enable real integrations or protected writes.

## Start the insulated UI

The optional Compose overlay is not part of the normal developer stack. Bootstrap
the existing private local environment file so it contains the **generated** monitor
reader and Grafana credentials. Supply reviewed, locally installed Prometheus and
Grafana immutable image references as `BUDDY_FLEET_PROMETHEUS_IMAGE` and
`BUDDY_FLEET_GRAFANA_IMAGE` (repository/tag plus `@sha256:<64 hex>`). Use neither
a floating tag nor remote data sources.

```sh
${COMPOSE:-docker compose} --env-file "$LOCAL_ENV" \
  -f infrastructure/compose/compose.yml \
  -f infrastructure/observability/compose.monitoring.yml \
  config --quiet
${COMPOSE:-docker compose} --env-file "$LOCAL_ENV" \
  -f infrastructure/compose/compose.yml \
  -f infrastructure/observability/compose.monitoring.yml \
  up --build -d fleet-state fleet-prometheus fleet-grafana edge
```

Grafana listens on `127.0.0.1:4301` only. Sign in as `fleet-operator` with the
locally generated Grafana credential; open **Buddy Operations → Buddy · Fleet Signal**.
The observer user can only execute the fixed aggregate `observability.fleet()` query,
not read source tables or write anything. Grafana and Prometheus get no Buddy DB
credentials and have only the internal monitoring network; Grafana also joins a small
`fleet-console` network solely so Docker can publish its loopback port. The gateway's
`/internal/metrics` is off ordinarily and not routable through the edge parser.
No trace exporter, user notification, or hosted dashboard is enabled. The small
local diagnostic span ring intentionally has no HTTP endpoint. Sampled request logs
carry server-generated request/trace IDs; metric labels never contain those IDs.

The overlay can be stopped without touching operational data or history. Keep the
0016 migration applied, disable monitoring, and use only the ordinary local profile
to withdraw scrape access. Do not remove operational volumes to roll back monitoring.

## Reading the panels

Queue depths and ages come from PostgreSQL; the goal wall-duration statistic includes
owner waits. HTTP percentiles use the bounded OTel histogram. A rate expression
requires a few scrapes before it has samples. Sandbox leases are not an OS process
count. Deadline overruns count unsuccessful completed attempt records past their
sealed deadline; they do not label opaque launcher failures as confirmed timeouts. USD costs are synthetic usage records. ACK lag measures delivery bookkeeping,
not child-ai's durable applied cursor, and covers only streams a learner is enrolled to
read; streams nobody reads are counted separately. L0 observation counts cannot approve or
change work. Metrics are global aggregates for this isolated fixture environment;
there is no project dimension that might expose individual owners. Missing or stale
measurements remain missing, never implicit success or zero.

The Alert thresholds are local drill thresholds, not measured production
availability guarantees. Rule tests: from `infrastructure/observability/prometheus`,
run `promtool check rules rules.yml` and `promtool test rules rules.test.yml`.
The local macOS ARM64 rule check used official Prometheus 3.17.0, archive SHA-256
`9b104a44c145964e774e03a846a81a7021afc2647410a8d486119ca72e8523df`
from [Prometheus downloads](https://prometheus.io/download/), extracting only
`promtool` after verification. The SDK is pinned to 1.46.1 in the checked lockfile.

### Telemetry unavailable
Check the Prometheus targets and the isolated read-only role first. Restore the
monitoring service or report visibility loss. Do not change execution policy or
assume the underlying work is safe.

### Unresolved protected effect
Inspect the durable fenced attempt and the exact provider state. Keep the physical
target quarantined until exact read-back or independent manual review. Never resend,
force-update, delete, or claim cancellation solved an unresolved effect.

### Owner decision delay
Inspect the reserved P0 delivery lane and its current lease or outage. Keep the
authoritative in-app question or approval available. Notification delivery and
read status are not a decision. Do not retry by sending a different notification.

### Learning ACK backlog
Inspect the learner's independently durable cursor against the last acknowledged
feed sequence. Pull again or restore from an approved checkpoint and replay the
archive. Never skip a gap or forge an ACK. Operator work remains independent of L0.

### Relay command stuck
A start, decision or cancel command left ordinary delivery. Read its `last_error`.
`EXHAUSTED` means Temporal was unreachable for longer than the fast retries; the relay
keeps trying it about every five minutes, and an operator can ask for one attempt now
with `--redrive-exhausted`. `CONFLICT` and `REJECTED` are never retried automatically:
compare the pinned run with the goal and decide. Never issue a second goal commit.

### Goal admission delay
Inspect relay acknowledgement and planner/worker availability locally. Reconcile
the existing start command and verify its history instead of issuing a second goal.
