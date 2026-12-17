# Deployment and scalability blueprint
## Local development (P00+)
Docker Compose evolves phasewise: api, db, temporal, worker, executor, runner, private artifact store, learner DB/pull consumer/service, Buddy feed and separate async shadow observer, workflow/notification relays, observability. Only edge/API developer port exposed to loopback. No secrets in image layers. Named volumes, health checks, separate roles and networks. Use fake provider by default. Pinned tags/digests and lockfiles. Document Apple Silicon compatibility and sandbox caveats; Linux disposable VM for stronger isolation where necessary.
## Pilot (P13 only after gate)
Single host/VM or segregated services based on trust: edge, core API, trusted worker, separate executor, runner on isolated execution host, learner independently isolated, private database/object store, secret manager, monitoring. Private networks and scoped identities; TLS; no public Temporal, DB, learner or executor. Inbound only through edge. Protected writes disabled until owner authorizes environment and live fixture smoke. No deployment automated by this handbook.
## Capacity sizing
Estimate active tasks using throughput x average duration (Little's Law in a stable system). If each sandbox task averages 60s and 4 slots, theoretical upper bound ~4/min before overhead; actual throughput must be measured. Model limits often dominate. Separate planning, build, verification, reconcile queues. Cap per-owner and global jobs; return 429/503 or queue with explicit deadline. Bound task graph, context size, model tokens, artifact sizes, retries.
- API horizontal stateless replicas, pooled DB connections; distribute pool budget (e.g., DB capacity minus reserve divided by max replicas), avoid N+1 and large JSON blobs.
- Postgres indexes on scoped access and queue status; bounded committed feed paging and durable outbox processing; monitor locks and WAL growth; retention and vacuum.
- Workflow worker concurrency based on queue capacity, Activity timeouts, provider rate limits. Do not schedule thousands of unbounded Activities.
- Sandbox scale via separate hosts, per-task ephemeral isolation, enforce quotas and cleanup. Never share writable working trees across goals.
- Learner independent scaling by ingest lag and advice QPS, checkpoint state; downtime not core dependency.
- Redis optional for ephemeral rate limits/cache, never authoritative approvals or action dedup; use DB transactions for correctness.
## V2 isolation and priority
- Learner pulls committed sanitized stream via internal read-only feed, narrow delivery ACK, separate learner DB. Bounded paging and per-stream cursor; monitor lag and retention floor. Backup archive/checkpoint, not silent cursor skip. Buddy core has no synchronous learner call.
- Dedicated L0 observer queue/process with independent budget, drop diagnostic requests on saturation; no planner reads. Priority notifier reserves P0 decision capacity, coalesces P2 progress, P1 completion needs durable delivery state.
- Target claims serialize competing actions on same repo/branch/PR key, keep locks off network, reconcile unknown before release. Different targets scale independently. Preserve exact hashes and resource quarantine on restore.
## Rollout
Use stage gates: clean local -> synthetic staging -> read-only pilot -> narrow approved disposable write -> production review. Build immutable images, version DB changes expand/contract, run replay histories for Temporal worker releases. Feature flags default deny, rollback by disabling feature and compatible image; preserve ledger/outbox/audit. Never roll back real effects by deleting records.
## SLO draft
Initial local benchmark target API metadata p95<300ms at 20 concurrent; 20 active workflows and cap 4 sandboxes; RPO<=5m / RTO<=60m pilot with configured backups. Measure instead of promising. For larger deployment set availability/error budgets after actual pilot; design HA database/Temporal with supported procedures and test failover. Do not add Kubernetes/Kafka until specific measured need.
