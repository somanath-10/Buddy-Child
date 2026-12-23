# P04 — Temporal GoalWorkflow, recovery and supervisor
**Depends on:** P03. **Goal:** execute harmless deterministic fake tasks durably; learn distributed workflow internals. **Study:** workflow history/replay, Activity, timer, signal, retries, leases/heartbeats, idempotency.
## Implementation sequence
1. Add pinned Temporal dev service/worker and persistence config to compose (local test environment). Verify SDK compatibility and start/stop docs. Workflow ID goal:<goal_uuid>. Core API never creates another independent scheduler.
2. Amend goal commit transaction: insert workflow start command/outbox atomically. Relay claims row, uses stable workflow ID with appropriate duplicate-start policy, reconciles existing workflow on uncertain ACK; only mark delivered if confirmed. Repair/reconcile orphaned commands on startup. Test crash after DB commit before start and after start before ACK.
3. GoalWorkflow: activities load committed goal & registry snapshot, plan and validate; schedule deterministic sorted ready tasks under concurrency cap, collect evidence, update task state via domain Activities, bounded retries and replan, verify and finalize. Model/DB/files/network are Activities; workflow code uses deterministic SDK time/timers. Activity inputs/outputs small IDs/refs, no credentials.
4. Implement fake runner Activities with stable logical operation ID (task/plan revision/operation), stored idempotent result. Distinguish orchestration history from task business status. Stale domain update uses expected_version/fence; reject old attempt. Record attempts and heartbeats; rely on Temporal for Activity liveness, do not add redundant competing leases. Runtime lease/fence relevant for external worker P06.
5. Add bounded retry policy: transient connection/429, max attempts; typed nonretryable invalid/deny. Use durable timer, cancellation signal/API. Implement real OwnerDecisionRequest/Answer store and authenticated answer endpoint (not approval); question signal ID dedup, early/duplicate signals and separate question expiry. DB signal command outbox ensures eventual delivery. Status WAITING_OWNER, cancel_requested, expired; resume from workflow history.
6. Verify fake task result schema+criteria, required failures block completion. Store error, evidence, activity attempt timestamps and trace references. UI/API projection with updated_at. Avoid false terminal state on active/uncertain side effects. Cap plan length/parallel slots/goal duration.
7. Add replay test histories and worker restart integration; version workflow definition and deployment strategy; use time-skipping SDK test environment for timers and real local Temporal for crash tests. Add separate worker processes to dev commands.
## V2 implementation requirements (mandatory)
- Implement goal/task/question transition tables from doc 10. Add OwnerDecisions repository, immutable question digest/version, choice/clarification/evidence_review, expiry via server time + durable timer, authenticated POST /questions/{id}/answer, idempotency. Questions cannot broaden committed scope or act as approval. Create question + priority notification record transactionally (minimal Notifier-owned outbox port/table in P04, fake delivery/in-app polling before full P12). Answer + durable signal command atomically; relay stable signal ID; worker reloads current persisted answer, never trusts signal payload.
- Use reasoned WAITING_OWNER states, race timer/answer CAS, stop scheduling on cancel, return PARTIAL only verified effects, UNCERTAIN/MANUAL_REVIEW path for P05 external effects. Preserve evidence for mixed tasks; bounded replan freeze old scheduling, wait/fence old attempts, invalidate old question/approval binding, verify compatible artifact reuse (P07 actual storage). Workflow version replay; no duplicate orchestrator.
- The goal deadline (73 h from workflow start) is not an owner cancel. Without an owner cancel the goal closes any open question, fences unsent actions and ends FAILED, or PARTIAL with verified effects (REQUIRES_REVIEW if an effect is unknown), with audit event `goal_limit_reached`. Gate the change with a workflow patch so recorded histories replay unchanged.
- Integrate volatile ProgressHint bus and durable command taxonomy (doc 12); progress drop/reorder is recoverable by API snapshot; no scheduling or critical signals through volatile bus.
- Establish concurrency fixtures: two goals independent workflow IDs, caps/fairness; same base immutable inputs and target key conflict rules consumed by Executor P05/P08. Avoid shared workspaces or duplicate started task IDs. Use exact gate fixture state and actual worker kill.
## Expected files
src/buddy/workflows/{goal_workflow,activities,relay,worker,signals}.py, owner_decisions/, module_events/, notifier/outbox.py, verification/, task repositories, workflow migration, infra compose Temporal, tests/chaos/test_worker_restart.py, tests/integration/test_workflow.py.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P04-T01 | valid goal DAG, fake tasks wait/dependencies | each dependent executes after parents; verification determines completion |
| P04-T02 | kill worker mid-Activity then restart | same workflow ID/history; previous logical result preserved; no duplicate effect |
| P04-T03 | transient failure and permanent invalid error | bounded retry only transient; no endless loop |
| P04-T04 | wait/signal duplicate/early/expiry/cancel | durable resume/cancel; correct state after restart |
| P04-T05 | stale worker fence, required task failure | stale result rejected; dependent blocked; no false success |
| P04-T06 | DB commit/start ACK fault / replay old history | one workflow; stuck command recovered; replay compatible |
| P04-T07 | question creation -> owner answer while worker down -> same workflow resumes | one persisted question/answer/signal; restart resumes once; no approval generated |
| P04-T08 | foreign/late/stale/duplicate choice or scope widening answer; timer race | CAS one answer or expiry; denied foreign/broad scope; no protected dispatch |
| P04-T09 | replan freezes old revision, stale result and compatible reuse | new validated revision, old attempts fenced; unmatched artifacts never reused; no completed required criterion forged |
| P04-T10 | drop/reorder volatile hints + lose durable signal ACK | business state unchanged; reconnect reloads; signal delivered once logically |
| P04-T11 | two concurrent goals and scheduling caps | distinct workflow IDs, no shared workspace/attempt state, cap enforced, expired waiter handled |
| P04-T12 | cancel/decline or mixed required/optional outcomes | no false completed/cancelled; state machine follows evidence/unknown semantics |
## Owner walkthrough
Start fake goal, see task progress. Stop worker during step, restart and inspect history; verify earlier steps not duplicated. Create a real scoped question, send duplicate authenticated answer/signal; same workflow resumes once. Cancel another goal and observe status. Run P00–P03 regression; use disposable services only.
## Stop gate
Require real Temporal restart test, not mock-only. Record workflow ID, before/after states, attempts, replay evidence. No protected action, actual repository or live external writes yet.
## Codex prompt
Implement P04 only using Temporal. Preserve one supervisor and separate domain state. Use fake Activities and durable start/signal outboxes. Demonstrate worker crash recovery, dedup, bounded retries and replay P04-T01–T12; all prior regression; evidence/P04-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P04-T12; preserve prior gate IDs. Report per-requirement evidence and stop.
