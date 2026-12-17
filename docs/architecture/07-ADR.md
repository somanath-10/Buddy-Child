# Architectural decision record (initial proposed decisions)
P00 reviewed A01–A23 against the source diagram and the V2 closure matrix. All 23 decisions are pending owner review for acceptance and freeze. The proposed P00 versions are recorded in [the gate report](../../evidence/P00-GATE.md). P00 follows the documented stack and authority boundaries. Future-phase decisions retain their documented effective phases.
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
| A21 | Private encrypted artifact store + explicit action/outcome links; key and digest attestation | integrity, scope and retention for evidence/approval; pilot fails closed if missing encryption |
| A22 | Distinct synchronous, volatile and durable communication | volatile progress may drop, no authority; critical signals persistent; reconnect reloads owned state |
| A23 | Learner feed ACK is delivery metadata; cursor owned by learner; nonblocking observer | pull fidelity, replay after ACK loss, no operational write grants or planner dependency |
