# P13 local capacity measurements

The data below come from the disposable P13 fixtures on 17 December 2026. This is a
short run on one arm64 Mac host (10 logical CPUs) and a separate local fixture engine
(Docker 29.5.2, aarch64, 2 vCPUs, 3,039,522,816 bytes of guest memory). No third-party
requests, live effects, deployments, or production payloads were involved.

## Real authenticated HTTP, read-only workflow snapshots

The client sent three bounded waves at each concurrency through loopback TCP to a real
Uvicorn gateway and PostgreSQL. Requests used scoped owner authentication. The table
does not include TLS edge latency, human review time, or large payload workloads.

| Concurrent requests | Samples | p50 / p95 / p99 (ms) | Responses/s | Unexpected errors | Peak sampled DB connections | Harness CPU (s) / peak RSS (MiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3 | 4.39 / 4.47 / 4.47 | 224.39 | 0 | 1 | 0.008 / 144.48 |
| 10 | 30 | 19.29 / 29.03 / 29.22 | 381.93 | 0 | 2 | 0.055 / 145.52 |
| 20 | 60 | 33.25 / 44.76 / 45.14 | 426.07 | 0 | 2 | 0.103 / 146.73 |
| 50 | 150 | 92.58 / 159.85 / 170.45 | 369.70 | 0 | 2 | 0.295 / 150.59 |

A separate, deliberately configured four-request actor limit returned four HTTP 200 and
six expected HTTP 429 responses in a ten-request burst. These rejections are backpressure,
not successful traffic or service errors. Short-window capacity flattened as concurrency
increased; the data are insufficient to isolate one bottleneck or predict sustained peak.

These direct tests raise the gateway peer and actor limits to isolate request handling.
In default local Compose, the gateway ignores forwarded headers and sees the edge as
the immediate peer. Routed API requests therefore share its pre-authentication
120-request-per-minute bucket, before the separate 60-request-per-minute per-actor
limit. The edge also limits each of its immediate peers. Do not extrapolate the
direct-loopback rates to sustained traffic through Compose or turn on arbitrary
forwarded-header trust to bypass the limit. Multi-replica limits and tenant fairness
require a separate approved deployment design and measurement.

The measurements above used a two-connection gateway pool. The gateway now
defaults to five owner-request connections (`BUDDY_GATEWAY_POOL_SIZE`, 1 to 32)
plus one separate connection that only writes identity-denial audits, so
unauthenticated traffic cannot hold the connections that owners need. Identity
lookups run read-only. Re-measure before relying on the table for a new pool size.

## PostgreSQL admission and actual Temporal workflow pressure

Each table row committed through the same scoped gateway, started genuine Temporal
workflows, and held that group briefly before opening the worker. Each accepted
manifest-only goal completed with two durable task attempts. The workflow completion
times start at the worker wave; commit-to-first-attempt includes intentional queue buildup
and relay delay. Each batch ran independently, not all sizes at once.

| Workflows | Before-worker queue | Commit p95 (ms) | First-attempt p95 (ms) | Completion p50 / p95 / p99 (ms) | Completed/s | Errors | Peak sampled DB connections | Harness CPU (s) / peak RSS (MiB) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 13.16 | 304.78 | 241.81 / 241.81 / 241.81 | 4.13 | 0 | 3 | 0.205 / 155.02 |
| 5 | 5 | 37.08 | 362.76 | 691.69 / 729.77 / 729.77 | 6.85 | 0 | 6 | 0.310 / 157.34 |
| 20 | 20 | 111.48 | 1289.62 | 1756.27 / 1981.76 / 1986.05 | 10.07 | 0 | 8 | 0.985 / 165.08 |
| 50 | 50 | 214.20 | 3450.50 | 4430.39 / 4837.47 / 4901.82 | 10.20 | 0 | 8 | 2.431 / 172.86 |

While 50 goals were already outstanding in one project, a new commit got HTTP 429 and
kept its draft editable. An exact retry returned the original goal ID. A settled goal
freed capacity. The admission limit is scoped to a project and enforced in PostgreSQL;
it is not a cross-project or cross-database quota. With the shadow consumer deliberately
stopped, the noncritical queue retained four and dropped 96 diagnostic intents; the 50 core
workflows still completed.

Migration 0020 adds a partial index by project over rows that count toward admission.
It does not change the 50-goal cap, status rules or exact-retry behavior. A test against
disposable PostgreSQL verified that the gateway-role admission query naturally used
the index with 4,000 synthetic rows (six counted across two projects) and still
returned the same per-project count before the migration, after it, and after
rolling back the index. This is a query-plan check, not a measured throughput gain.
Apply in a reviewed migration window: building the index can block goal writes
while it scans the existing table; rollback removes only the index.

## Separate fixture protection measurements

- Six actual sealed Docker fixture runs completed in 0.966 s with at most four real
  containers simultaneously and no fixture container left over. An observation barrier
  in this test let the first four real creates finish before attach. The launcher holds
  its slot through actual cleanup. This is one launcher, not 50 Docker workloads or
  global multi-host scheduling.
- Four of ten simultaneous model-cost reservations were accepted. Repeated spend on
  the same already-settled scope was denied by the fixture 1,250-unit budget; independent
  scopes could proceed after the reservation limit cleared. The budget experiment did not
  call a live model provider.
- Eight exact redeliveries and one conflicting physical-target attempt exercised real
  PostgreSQL fences in a 272.14 ms contention wave. Two independent targets produced one
  synthetic Git effect apiece; neither duplicates nor the conflicting effect were sent.
- A P0 question dispatched in 6.49 ms on a ready notifier against a 1,000 ms local target,
  while P1 was held and 480 progress transitions coalesced into 12 records. The separate
  connection-readiness probe took 14.29 ms. An earlier cold concurrent fixture start
  missed the lane-acquisition window; these measurements do not promise a cold-start SLA.

Percentiles use nearest rank and small samples (the single-workflow row is one observation).
DB connections are sampled, so brief peaks may be missed. CPU is measured for the host
Python harness and gateway, not individual guest services. RSS is the harness PID's
cumulative high-water mark. No performance baseline from a production system or prior
release was measured; these experiments do not support a 10,000-user or production claim.

## Optional local aggregate model budget

Set `BUDDY_MODEL_PROJECT_BUDGET_MINOR` to a nonnegative integer in the local
Compose environment to cap each project's daily model usage across *all*
draft, goal and task scopes and both fake profiles. No amount is set by
default: the owner chooses it. Compose passes this setting and the window below
to the API and the workflow worker, both empty by default. The same value must be set
on every trusted model-calling process (API, workflow worker, and any standalone
fixture launcher); restart them consistently after a policy change. Unset or empty
preserves the scope-only budget used for the original measurements. Zero denies
all model dispatch. Invalid values stop gateway construction instead of silently
disabling the cap.

With a cap set, usage counts over a rolling window of one day (86,400 seconds)
unless `BUDDY_MODEL_PROJECT_BUDGET_WINDOW_SECONDS` (1 to 31,622,400) sets
another on the same processes; outstanding reservations always count. The
window has no effect without a cap. An invalid window stops gateway
construction. It uses the existing synthetic accounting units, not a suggested dollar
budget. Before each dispatch, the same PostgreSQL transaction checks the global
in-flight count, the scope's spend, and (if configured) the project's spend.
A known result uses its settled amount; pending or unknown billing counts the
whole reservation, once. Reaching the exact limit is allowed; exceeding any
spend limit returns `MODEL_BUDGET_DENIED` (`retryable: false`) before the
provider is called. When the project cap caused it, the message says so:
"This project's daily model spending cap was reached." (or names the configured
window). A keyed draft that replays a recorded denial gives the generic message.
The web and mobile apps show their own fixed text for `MODEL_BUDGET_DENIED`:
the project's spending cap was reached and the model was not called. A full in-flight cap with spend still available returns
`MODEL_CAPACITY_BUSY` (`retryable: true`) instead. A fresh
scope, worker restart or fallback does not reset project spend. Different
projects have separate totals and still share the existing in-flight cap. No
schema migration is required. When enabled, the aggregate scans that project's
indexed ledger history during admission. This is a local correctness check, not a
demonstrated high-volume quota service. To restore scope-only behavior, unset the setting
on all model callers and restart; retain the ledger. Real actor/provider quotas,
a default cap amount, and live billing policy remain unspecified.

## Reproduce

Run the required fixture checks on the approved disposable loopback stack:

```sh
make test-gate GATE=P13-T04
make test-gate GATE=P13-T11
```

For the project-budget contract, run:

```sh
uv run --locked pytest -q --require-no-skips tests/p02/test_project_budget.py tests/p13/test_budget_failure_contract.py
```

These exercise authenticated draft routes, separate API/worker database roles,
competing scopes, an uncertain provider outcome, exact-limit behavior, both fake
profiles and the legacy setting. They do not exercise a real provider or billing account.

T04 and T11 record actual run measurements with their gate evidence. Re-run the full
regression after edits; results vary with machine resources and concurrent test pressure.

### Browser read backpressure

For a 429 on a read, the web console respects the fixture's delta-seconds
`Retry-After` for automatic and manual reads in that owner session. It uses
a monotonic deadline with a 60-second default for a missing or unsupported
header and bounds header values to 1–120 seconds. The console does not
automatically replay any mutation. This reduces unnecessary local polling;
it does not change or distribute the gateway's admission limits.

The gateway's own defaults leave room for that polling. One console tab polls
at most about 24 reads a minute on any one screen (all polling reads together
add up to about 48). On every screen that includes the notification list and at
most 6 checks of whether a listed decision still waits. A goal page also rereads
its timeline, questions and actions when the workflow state changes, about 75 a
minute at worst. The owner limit
`BUDDY_ACTOR_LIMIT_PER_MINUTE` defaults to 240 so that two busy tabs plus owner
actions fit; the per-source limit `BUDDY_REQUEST_LIMIT_PER_MINUTE` defaults to
320 so one owner's machine is not capped first. Without
`BUDDY_TRUSTED_PROXY_NETWORKS`, every client behind the Compose edge shares one
source bucket. Both are settings and Compose passes them to the API.
`tests/security/test_rate_limit_defaults.py` recomputes the console polling
from `apps/web-console/src` and fails if a default leaves less headroom.
