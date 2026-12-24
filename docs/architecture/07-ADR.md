# Architectural decision record
P00 reviewed A01–A23 against the source diagram and the V2 closure matrix. The owner accepted and froze A01–A23 as documented on 17 December 2026 at P00 commit `96ffe1c`. The tested P00 versions are recorded in [the gate report](../../evidence/P00-GATE.md). P00 follows the documented stack and authority boundaries. Future-phase decisions retain their documented effective phases.
| ADR | Decision | Rationale / downside / revisit trigger |
|---|---|---|
| A01 | Modular monolith core; isolated Executor, runner, learner | fewer distributed writes; more deployment isolation than pure monolith; split core only after measured bottleneck |
| A02 | Python/FastAPI/Pydantic, SQLAlchemy/Alembic, PostgreSQL | strict typed contracts, transactional consistency; ORM complexity; use profiling and explicit SQL where necessary |
| A03 | Temporal one GoalWorkflow per goal | recovery and timers without custom workflow engine; infrastructure and determinism learning curve; no duplicate orchestration authority |
| A04 | No LangGraph initially; optionally bounded within agent activity | simple auditable loops first; graph library justified only by explicit agent complexity |
| A05 | Fake adapters default; narrow GitHub source/issues/PR adapter first | deterministic verification, controlled blast radius; no generic tool ecosystem initially |
| A06 | Explicit policy + protected executor and ledger | LLM not authority; unavoidable remote uncertainty reconciled; no exactly-once network guarantee |
| A07 | Per-task isolation, network deny, scoped read broker | hostile/untrusted code risk; stronger sandbox for broader use; local fixtures only until evaluated |
| A08 | DB outbox + learner-initiated sanitized cursor pull (no push) before Kafka | modest scale and atomic durability; backpressure; add broker only based on measured load |
| A09 | PostgreSQL + optional pgvector, private S3/MinIO | fewer dependencies, logical ACL; vector ranking not permission control |
| A10 | child-ai independent DB and L0 | failure and authority isolation; asynchronous L0 observer cannot change or block plan; no neural training requirement |
| A11 | Beta-binomial context ranker first | transparent increments/corrections; does not remove confounding or guarantee causality |
| A12 | React/Vite + Expo at P12, API-first prior | test backend before UI/voice; separate deployables |
| A13 | Single-owner first, scoped project membership from start | simplify initial access, prepare isolation; multi-tenant release needs additional review |
| A14 | Docker Compose local, pilot single server; optional Redis, no Kubernetes until justified | low ops overhead; not HA; validate recovery before expanding |
| A15 | Evidence-gated phases, deterministic CI | avoid superficial demo-driven progress; requires real test and owner review every phase |
| A16 | One authoritative record owner; outcome + event atomic; explicit cross-owner ports | avoids competing writers and fabricated learning labels; separate process DB grants and same-DB constrained transaction composition |
| A17 | Separate owner question and protected approval state machines; immutable plan revisions | human decision can resume durable flow but cannot grant permission; bounded revision and target claims |
| A18 | Fixed-owner operational notifications only; priority before progress | no arbitrary messaging exception; owner-registered recipient, fixed templates, otherwise Policy/Executor required |
| A19 | Purpose+agent+data-policy model routing; two fake profiles and optional real providers | deterministic testing and scope-bound failover; no unreviewed data egress |
| A20 | External issue and package/tool catalog reads; issue mutation/dynamic activation deferred | source fidelity without uncontrolled writes/tools; new schema and owner approval needed for future expansion |
| A21 | Private encrypted artifact store + explicit action/outcome links; key and digest attestation | integrity, scope and retention for evidence/approval; pilot fails closed if missing encryption. Artifacts are readable for 30 days; a hold or evidence link keeps one readable for as long as it lasts (owner choice, migration 0034), and an unkept artifact still expires. Downside: with no hold or link release yet, kept evidence stays readable indefinitely |
| A22 | Distinct synchronous, volatile and durable communication | volatile progress may drop, no authority; critical signals persistent; reconnect reloads owned state |
| A23 | Learner feed ACK is delivery metadata; cursor owned by learner; nonblocking observer | pull fidelity, replay after ACK loss, no operational write grants or planner dependency |

## Proposed, awaiting the owner

These are **proposals, not accepted decisions**. A24–A31, A33 and A34 are implemented for review, because the owner asked on 22 December 2026 for the reported issues to be fixed. The owner approved A30 and A31 individually and asked for the remaining items on the same day. A32 is withdrawn.

| ADR | Proposal | Rationale / downside / open question |
|---|---|---|
| A24 | Slow relay lane after the fast retry budget; repeatable operator redrive | an outage delays a command instead of losing it; `CONFLICT` and `REJECTED` still need manual handling |
| A25 | Separate Temporal deliveries from SQL attempts | an outage no longer uses up the three admitted task attempts; a goal can stay open longer before it is reported |
| A26 | One takeover of an abandoned plan claim after a ten-minute lease | a crash no longer strands a goal; it can cost one extra charged model call |
| A27 | Ask the Executor again when no ledger row exists or the target is busy; do not count unreachable reads | approved work survives an Executor or provider outage; still one send per approval |
| A28 | Read-only settlement of quarantined effects after a goal ends | exact proof can free a target; GitHub absence is never treated as proof |
| A29 | Learner failure samples only from independently sealed failing checks | timeouts, launcher errors and unexpected exit codes stay excluded; see A31 |
| A30 | Automatic erasure of expired inbox text | approved by the owner on 22 December 2026; permanent, and excludes memory facts and artifacts |
| A31 | Let the sandbox launcher and runner pass on a well-formed failing report | **approved by the owner on 22 December 2026.** A reported failure is only a claim: Verification must repeat the launch and see the test fail itself. A failure of the known correct change is refused, because it means the checker broke. The default fixture always writes the correct change; `DockerSandbox.build(wrong_change=True)` is a host-only choice that makes one fixed wrong edit |
| A32 | ~~Abstain when only one strategy is allowed~~ | **withdrawn.** `shadow.requests` admits exactly one strategy per request, so this would make every live observation an abstention. It needs multi-strategy requests first |
| A33 | Owner release of a target that has no provider proof | a separate, expiring owner decision for one exact attempt, applied by the Executor after one more read. The action stays `MANUAL_REVIEW` and can never be sent again. Allowed only after the goal ends and one hour in review. A very late send could still land; Git targets are create-only, so it would show as a conflict |
| A34 | Erase conversation text only on request | the owner said this is test data, to be erased after testing. There is no timer. Drafts that became goals are kept, because the goal is bound to them |
| A35 | Buddy Guard: a standalone, dependency-free approval gate for third-party AI apps (`guard/`) | the owner asked on 22 December 2026 for something easy to set up and useful to everyone; this scope is a proposal, not an individually accepted decision. It applies Buddy's rules (default-deny, approval bound to one exact payload, expiry, no silent repeat of an uncertain effect) to MCP tools. It imports nothing from Buddy, holds none of its credentials and is not a route around the Executor. Downsides: the tools it runs are real, chosen by its user; it cannot contain an agent that has an unrestricted shell as the same user. Open: remote servers, and an outside audit. The owner chose the MIT licence on 22 December 2026 |
| A36 | Build all images on Alpine, with locally patched PostgreSQL and Temporal images | **approved by the owner on 24 December 2026.** Debian still had 87 or more HIGH or CRITICAL advisories without a fix, and no official PostgreSQL or Temporal image was clean. The release rule stays at zero. The scan must now name the exact patched image IDs that were tested. Costs: these two images must be rebuilt for new advisories, and older PostgreSQL data must be exported and imported |
