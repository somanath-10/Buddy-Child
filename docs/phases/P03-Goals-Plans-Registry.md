# P03 — Goals, tasks, planning and capability registry
**Depends on:** P02. **Goal:** committed scoped goal -> validated immutable plan revision; no execution. **Study:** state machines, DAG/topological sort, idempotency, capability contracts.
## Implementation sequence
1. Create goal domain aggregate, task/attempt, plan revisions/dependencies, commit idempotency table. Draft commit requires authenticated owner and explicit POST with expected version and Idempotency-Key. In one transaction check scope/draft status, compare hash, create goal; same key+body returns same goal, changed body 409. Draft unique commit. P04 adds workflow start command.
2. Model planner receives bounded draft/goal context and registry snapshot; return plan schema (contracts/plan.schema.json), task IDs, dependencies, capability IDs, required status, typed input refs and criteria. No executable shell text or authority from model.
3. Validate schema then DAG: unique node IDs, known dependency IDs, no self/duplicate edges, topological sort and cycle detection; ensure all required tasks reachable and measurable criteria, scope consistent, max 30 tasks, allowed operation/risk/budget/timeout. Reject unsafe/prohibited operation even when graph valid. One bounded replan on invalid within budget; no authority escalation.
4. Registry versioned config and typed agent definitions: Builder supported, Reviewer read-only; Researcher and Comms disabled. Registry pins capabilities and input/output contracts, tools, risk, resource ceilings. Selection deterministic by required capability + pinned version; if disabled/mismatch fail/replan within constraints. Feature flag false by default for deferred tools.
5. Implement task domain transition guards and immutable plan revisions. Disallow agent direct task state updates. Add pure ready-task function, deterministic sort, bounded parallel slots; no second live scheduler. Test optional failures vs required criteria. Plan status can be VALIDATED, not completed.
6. Add GET goal/tasks and scoped list; add draft->goal API with 202 committed. Generate planning via explicit trusted service for P03; switch to workflow Activities in P04. Status evidence includes plan hash/version and validation errors.
7. Build sample DAG for disposable repository: inspect -> baseline and analysis concurrently -> patch -> verify -> propose publication (deferred) disabled until P08. Store fixture in tests.
## V2 implementation requirements (mandatory)
- Add plan_revision with pinned scope/criteria digest, registry manifest and strategy catalog version; proposal plan contains allowed capability and strategy proposal, validator/selector writes trusted TaskStrategySelection separately. Schema is shape only: unique IDs, DAG duplicate/self/missing dep, explicit predicate registry and comparator/unit allowed per predicate, goal required criteria coverage, timeout/turn caps, no stale registry version. Reject strategy incompatible with task/capability.
- Add logical_work_id per selected strategy evaluation; attempts share ID for retry; material replan creates new work ID, reused independently verified artifact does not create new trial. Store source_suggestion_id/ref in committed draft->goal->task lineage. Explicit owner commit with idempotency, freeze approved version; no automatic goal creation from suggestion.
- Prepare revision lifecycle DRAFT/VALIDATED/ACTIVE/SUPERSEDED; old revision immutable, bounded replan, no obsolete approval/result reuse. Actual supervisor runs in P04. Adopt doc 10 state and optional dependency semantics.
## Expected files
src/buddy/{goals,tasks,plans,capability_registry}/; configs/capabilities.*; migrations; tests/unit/test_dag.py, test_transitions.py, tests/integration/test_goals.py; contract examples.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P03-T01 | valid DAG with independent tasks | topology and ready order correct; immutable plan revision |
| P03-T02 | cycles, missing dep, duplicate/self edge, excessive tasks, invalid criteria | reject all before scheduling |
| P03-T03 | commit retry/concurrent idempotency/different body | one goal; conflict on changed payload; no duplicate |
| P03-T04 | invalid state transition/stale version/required failure | typed conflict; no false completion |
| P03-T05 | disabled agent, wrong version, read-only reviewer write request | rejected registry selection |
| P03-T06 | model proposes out-of-scope tool/deploy despite valid schema | validator rejects; no task execution |
| P03-T07 | accepted suggestion -> separate commit / repeated commit | goal 0 before explicit commit; one goal, lineage preserved; P04 will start one workflow |
| P03-T08 | strategy catalog/selector pin and semantic plan probes | reject unknown/incompatible strategy, duplicate ID/self/cycle/missing dep/unsupported predicate; trusted version pinned |
| P03-T09 | plan revision and optional dependency semantics | immutable old revision; no ready on failed required or optional dependency unless reviewed new plan; stale result blocked |
## Owner walkthrough
Commit one draft twice with same key; confirm same goal ID. View validated graph. Submit cyclic fake plan and inspect diagnostic. Disable Builder config and verify selection fails. Goal cannot progress to completed because executor not enabled. Run P00–P02 regression.
## Stop gate
No workflow worker yet. Do not execute real task. Report actual plan graph, task statuses, error codes and idempotency proof.
## Codex prompt
Implement P03 only: explicit commit, goal/task state machines, dependency validation, pure ready-set scheduler and capability registry. Follow data ownership, immutable versioning and budget rules. Run P03-T01–T09 and prior regression; evidence/P03-GATE.md; stop for approval.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P03-T09; preserve prior gate IDs. Report per-requirement evidence and stop.
