# High-level design (HLD)
## 1. Product motive and scope
A single owner gives Buddy goals through web/phone; Buddy understands intent, plans, selects capabilities, executes isolated work, waits for approvals, verifies outcomes and learns from validated experiences through a separate advisory learner. Initial use case: review a disposable code repository, produce an optimization patch, run tests, show evidence and optionally publish an approved branch and pull request. No general unrestricted shell or self-directed background goals; no automatic deployment, merge, money movement, communication, privileged maintenance, arbitrary browsing, or self-changing policy. Researcher and Comms disabled. No claim of AGI or biological childhood learning.

| Layer in source diagram | Planned boundary |
|---|---|
| Access | Edge TLS proxy, gateway, web, phone, verified webhook/email/messaging (and scoped issue reads) into inbox only |
| Buddy Core | conversation, goals/tasks, context/memory, inbox/notifier, supervisor, registry, model gateway, policy and executor client, learning boundary |
| Agent Runtime | task runner, sandbox manager, restricted egress/read broker |
| External Systems | multiple model-provider profiles, speech/push/messaging, GitHub source/issues/PRs, approved package and tool catalogs, deferred optional integrations |
| Operational Truth | PostgreSQL domain schemas, Temporal orchestration history, encrypted artifacts, secrets |
| child-ai | ingestion, engine, independent state, advice, trust ladder |
| Cross-cutting | logs/metrics/traces, audit, flags/kill switch, CI, deployment, restore |

## 2. Context and deployment
```mermaid
flowchart TD
  Owner["Owner web / mobile"] --> Edge["TLS edge proxy"]
  Ext["Email / messaging / webhook"] --> Edge
  Edge --> API["Gateway / Buddy API"]
  API --> Inbox["Inbox: data only"]
  API --> Core["Buddy domain modules"]
  Core --> Temporal["Temporal service + GoalWorkflow"]
  Temporal --> Worker["Trusted workflow/activity worker"]
  Worker --> Model["Model Gateway"]
  Model --> MP["Model provider"]
  Worker --> Reg["Capability Registry"]
  Reg --> Runner["Agent Runner"]
  Runner --> SB["Per-task isolated sandbox"]
  SB --> Read["Read broker (bounded)"]
  Read --> Git["Code hosting (scoped source/issues/PR reads)"]
  Read --> Catalog["Controlled package/tool catalog"]
  Core --> Questions["Owner decision service"]
  Questions --> Notifier["Priority owner notifications"]
  Notifier --> Owner
  Worker --> Policy["Policy"]
  Policy --> Executor["Only protected write executor"]
  Executor --> Secrets["Scoped secret manager"]
  Executor --> Git
  Core --> PG["Operational PostgreSQL"]
  Worker --> PG
  Policy --> PG
  Executor --> PG
  Runner --> Art["Artifact store"]
  PG --> Outbox["Scrubbed committed event feed"]
  Ingest["child-ai pull consumer"] -->|"GET after durable cursor; narrow ACK"| Outbox
  Outbox -->|"Response: sanitized events"| Ingest
  Ingest --> Learner["Learner engine + independent DB"]
  Learner --> Advice["Read-only advice API"]
  Worker -. "noncritical context snapshot only" .-> Observer["Separate async L0 observer"]
  Observer --> Advice
```
Arrows are logical calls, not universal execution order. Temporal, Executor, sandbox and learner run separately from the core process. The core starts as a modular monolith (one repo/deployable API) to reduce distributed consistency complexity. Separate trust boundaries, not gratuitous microservices. Worker queues split on resource profile (planning, build, verify, protected action, reconcile). External protected writes never occur via generic model tools.
## 3. Component responsibilities and failure policy
| Component | Input → output | Failure behavior |
|---|---|---|
| Edge/Gateway | verified request → actor context | reject unauthenticated, oversized or rate-limited input |
| Inbox | verified provider event → scoped item/suggestion | dedup, owner accepts to draft only; explicit separate goal commitment |
| Conversation | owner words → intent draft | ambiguous → clarify; never infer approval |
| Context | scoped query → relevant fact references | missing/stale → mark unknown; fail closed on scope |
| Goals/Tasks | draft/plan → committed goal and tasks | transaction, optimistic version; no direct agent writes |
| Registry | task spec → eligible pinned capability | invalid/disabled → fail or replan under scope |
| Model Gateway | typed request → validated result/usage | bound retries/time/cost; safe fallback or fail |
| GoalWorkflow | committed goal ID → durable execution | replay, checkpoint, signal, cancel, bounded retry |
| Policy | typed immutable action + trusted actor → decision | default deny/fail closed; require approval for writes |
| Executor | authorized action ID → receipt | revalidate; unknown outcome reconcile; never blindly retry |
| Runner/Sandbox | task/spec refs → result + artifact refs | timeout, terminate, bounded resources, clean up |
| Verifier | expected criteria + evidence → verified outcome | deterministic tests first, uncertainty → owner review |
| Artifact store | scoped bytes → immutable reference/hash | reject wrong size/type/hash; do not mark result complete |
| Learning boundary | authoritative outcome → sanitized event | transaction + outbox; schema reject/quarantine |
| Learner | event → state, correction, model snapshot | idempotent replay; no effect on operations if down |
| Advice | context → typed candidate IDs / abstain | timeout/circuit breaker; L0 logged only |
| Notifier | user-relevant event → notification | async retry/dedup; does not mutate approval state |

## 4. End-to-end execution
```mermaid
sequenceDiagram
  actor O as Owner
  participant A as API
  participant W as GoalWorkflow
  participant R as Runtime
  participant P as Policy
  participant E as Executor
  participant G as GitHub
  participant L as Learning boundary
  participant C as child-ai
  participant S as Async shadow observer
  O->>A: Draft and commit scoped goal (idempotency key)
  A->>A: DB transaction: goal + workflow start outbox
  A-->>O: 202 + goal ID
  A->>W: Start stable workflow ID (relay)
  W->>W: Plan activity, validate DAG, pin capabilities
  W-->>S: Noncritical sanitized context snapshot (no reply awaited)
  par Independent observer
    S->>C: Read-only advice request (bounded timeout)
    C-->>S: Advisory results or abstain
  and Core work independent
    W->>W: Select pinned strategy without advice
  end
  W->>R: Run bounded isolated task
  R-->>W: Artifact refs and proposed actions
  W->>W: Verify evidence
  W->>P: Propose immutable action
  P-->>O: Approval required
  O->>A: Approve exact hash, after authenticated review
  A->>W: Approval reference signal
  W->>E: Execute action ID
  E->>P: Revalidate and claim current approval
  E->>G: Scoped write
  G-->>E: Receipt or uncertain outcome
  E-->>W: Verified receipt or reconcile-needed
  W->>W: Verify independent evidence and completion predicates
  W->>L: Verification-owned outcome + eligible event in one DB transaction
  W->>W: Finalize goal truthfully
  C->>L: Pull committed events after learner cursor
  L-->>C: Sanitized event page
  C->>C: Transactional learning update + cursor
  C->>L: Narrow delivery ACK after commit
  A-->>O: Status and evidence
```
A branch publish and PR creation are distinct actions; build dependency/approval accordingly. Owner authorization is not derived from a prompt, voice recording, model result, incoming email or advice.
See 10-Owner-Interaction-and-Workflow-State-Machines.md for inbox accept, durable questions, state/replan and conflicts; 11-Authority-Data-and-Action-Contracts.md for single writers/ledger; 12-Integration-and-Communication-Contracts.md for routing, adapters and notification policy; 13-Learner-Pull-Provenance-and-Shadow.md for canonical pull, evidence lineage and nonblocking shadow observer.
## 5. Nonfunctional requirements (initial design targets, not measured claims)
- Security: no external protected write without valid authorization, no cross-scope read, no secret egress; zero violations in negative tests. Explicit risk classification and kill switch.
- Correctness: no duplicate logical goal for same caller/key/body; no duplicate committed experience update; uncertain external write never retried indiscriminately.
- Local API response p95 < 300 ms for metadata under 20 concurrent users (excludes models/external services); start requests return 202. Initial capacity benchmark 20 concurrent active workflows, 4 sandboxes, bounded queue. Test and adjust based on actual hardware.
- Reliability: workflow resumes after API/worker restart; durable approvals survive; graceful shutdown; outbox continues independently of child-ai.
- Initial recovery objectives: RPO <= 5 min, RTO <= 60 min for supported pilot environment, conditioned on configured backup/PITR and measured restore; no promise until P13 demonstrated.
- Cost: per-goal/tenant hard budget reservations and per-call token ceilings; local deterministic fake CI; no unbounded loops.
- Data protection: encryption in transit/at rest, owner/project segregation, retention policy (proposed: inbox raw 30d, artifacts 30d or while held or linked as evidence, learning scrubbed 180d, audit 365d; review before production), deletion/correction workflow.
## 6. Scaling strategy
Keep core monolith unless measured reasons justify splitting. Stateful database and Temporal are not caches. Redis is optional for ephemeral rate limiting/cache, no authoritative approvals. Limit active workflows per owner and global, queues per worker role; apply backpressure. Horizontal scale API and workers independently; sandbox CPU/memory/disk/network quotas; model provider concurrency limits; DB connection pool budget based on measured DB capacity; use pagination/indexes, not unbounded scans. Scale learner separately; its downtime cannot delay task completion. See operations/Scaling-Deployment.md for release stages.
## 7. Explicit exclusions
- Open-ended autonomous recursive agents, multi-agent peer delegation that creates goals, model-generated SQL or shell on host, arbitrary MCP servers and dynamic tool install.
- Neural fine-tuning in production, learned authorization, direct learner access to operational DB, unrestricted memory ingestion, self-modifying code.
- Full multi-tenant SaaS, HA guarantees, 10k concurrent tasks and human-like learning are not implied by the diagram. Add only after measured capacity and threat analysis.
