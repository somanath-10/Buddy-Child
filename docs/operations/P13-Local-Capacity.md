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
freed capacity. This is per-project local admission, not a multi-host quota. With the
shadow consumer deliberately stopped, the noncritical queue retained four and dropped
96 diagnostic intents; the 50 core workflows still completed.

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

## Reproduce

Run the required fixture checks on the approved disposable loopback stack:

```sh
make test-gate GATE=P13-T04
make test-gate GATE=P13-T11
```

T04 and T11 record actual run measurements with their gate evidence. Re-run the full
regression after edits; results vary with machine resources and concurrent test pressure.
