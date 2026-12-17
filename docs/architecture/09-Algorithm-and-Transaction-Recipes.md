# Implementation recipes — critical algorithms and transaction boundaries
These are deliberately pseudocode, not production-ready source. Use the pinned API version and actual database/SDK in each phase. Every operation must enforce scope, version and audit; examples omit nonessential fields.
## A. Goal commit and starting durable workflow (P03–P04)
```text
BEGIN
  validate trusted actor, scope and draft version
  lookup scoped caller/idempotency key
  if existing:
    if digest differs -> conflict; else return stored goal_id
  lock draft; check status and unique committed draft_id
  insert goal (COMMITTED)
  insert idempotency record (unique actor/operation/key)
  insert workflow_start_command (unique goal_id; workflow_id=goal:<id>) [P04]
  append audit
COMMIT
return 202 goal_id
```
If concurrent INSERT conflict, transaction rolls back then read winning idempotency record and compare body digest. Relay starts workflow using stable ID; start ACK lost → describe workflow and verify identity, not create new goal/workflow. No external I/O inside transaction.
## B. DAG validation and scheduling (P03–P04)
```text
validate unique task_ids and registry capabilities
for task:
  assert all dep IDs exist and no self/duplicates
  assert scope, resource limits and criteria types authorized
  indegree[task] = len(dependencies)
  for dep: adjacency[dep].append(task)
ready = min-priority queue sorted by stable task_id with indegree == 0
while ready:
  pop next node; append to topological_order
  for successor in sorted(adjacency[node]):
    decrement indegree; enqueue if 0
if len(order) != len(tasks): reject cycle
```
Runtime ready-set requires every required dependency COMPLETED and verified; denied/failed/uncertain required dependencies block tasks. Optional tasks can fail only under explicit plan semantics; never erase required criteria. Bound slots and total attempts; replan publishes a new validated revision before scheduling; do not mutate running task IDs or approved action payloads. Topological sorting complexity O(V+E) with FIFO, or O((V+E) log V) upper-bound using deterministic priority queue.
## C. Durable GoalWorkflow orchestration (P04+)
```text
workflow(goal_id):
  snapshot = activity(load_and_validate_goal)
  plan = activity(generate_and_validate_plan, snapshot.ref)
  while bounded and not terminal:
    observe durable signals; check cancellation/deadline
    schedule ready set with concurrency cap via Activities
    await results / durable decision timer
    idempotent activity records result evidence or failure
    if protected action proposed:
      decision = activity(prepare_and_decide, immutable_action_ref)
      if DENY: record blocked; NEVER dispatch
      if ALLOW: bounded nonprotected service only; NEVER protected executor
      if NEEDS_APPROVAL:
        wait durably for exact current approval or expiry/cancel
        if current valid approval AND not cancelled:
          result = activity(executor_by_action_id)  # independent authorization
          if UNKNOWN: activity(reconcile_by_action_id)  # no blind retry
        else: record denied/expired/cancelled; no dispatch
    if clarification needed:
      create typed question + outbox; wait durable answer/decline/expiry
      reload accepted scoped response and revalidate within original scope
    replan bounded if justified within same goal scope
  outcome = activity(verify_and_finalize, all_evidence_refs)
  return outcome.ref
```
Workflow history records decisions and small references; Activity side effects idempotent. Use durable SDK primitives, not random time/sleeps or network in workflow. Every logical operation ID stable over Activity retry/replay; plan revisions distinguish genuinely new work. Use versioning/replay before code update.
## D. Claim and dispatch protected external effect (P05)
```text
prepare:
  action = strict validated canonical payload
  immutable hash = SHA256(canonical bytes)
  policy decision = rules(trusted scope, action, current policy, flags)
  if needs approval:
    require owner approval bound to action_id, hash, owner, scope, expiry, policy_version

claim in trusted transaction:
  lock proposal + relevant approval + action ledger row (in consistent lock order)
  recompute/check immutable digest, fresh scope, approval, current policy, kill switch
  if invalid -> deny, no dispatch
  if SUCCEEDED -> return prior receipt
  if UNKNOWN/EXECUTING -> reconcile, never parallel dispatch
  create ledger claim with monotonic fence and unique action ID
  record attempt (RESERVED/EXECUTING) before remote call
commit
recheck current authorization immediately before dispatch; do not claim perfect atomicity across networks
call only typed adapter with scoped credential + stable operation identity
if verified response:
  transaction: update ledger where fence matches (SUCCEEDED), append receipt
elif definite no-effect error:
  transaction: FAILED_DEFINITE; retry only with current authority and classification
else:
  transaction: UNKNOWN; reconciliation job
```
Crash after claim but before dispatch may be indistinguishable from crash after external effect. Treat stale EXECUTING as potentially UNKNOWN; query provider. If exact effect found -> success; if provably absent and no competing/in-flight request -> fresh authorized retry; otherwise manual review. Revocation affects future dispatch and cannot undo already sent request. Use synthetic counter tests with fault points at claim, call, remote commit, response, local receipt commit. Database unique constraint prevents duplicate ledger row, not duplicate external effect by itself.
## E. Experience outbox and ingest (P09)
```text
operational DB transaction:
  write authoritative VerifiedOutcome once per logical_work_id/selection_id
  unique outcome/kind/revision; independent evidence predicates and selected strategy ref
  event = deterministic_scrubber(verified metadata)
  allocate seq under per-stream row lock; INSERT outbox(unique event_id, stream+seq)
  commit outcome and event
learner pull loop:
  GET committed sanitized page after last durable cursor (bounded batch)
  retry pull with same cursor on response loss; no push endpoint
learner transaction:
  check strict schema, hash, source and stream cursor
  if event_id exists and digest same -> ACK after checking state
  if event_id exists and digest different -> quarantine, alert
  if seq > cursor+1 -> buffer/retry, do not advance cursor
  if seq == cursor+1 -> insert event + contribution update + cursor advance atomically
  if seq <= cursor with unknown ID -> conflict, quarantine
  commit; then send narrow authenticated ACK (delivery metadata only)
```
Keep sequence allocation transactional (not sequence values with gaps from rollback). Use per-stream version and deliberate bootstrap snapshot. Learner can pull duplicate event or retry ACK after loss; ACK never changes processing cursor. Corrections/tombstones are ordered events referencing original contribution and revision; correction before event must not corrupt stats; missing original requires replay/quarantine.
## F. Bayesian ranker and correction (P10)
```text
key = (task_type, complexity, environment, compatible_agent_major,
       selector_version, verification_rule_version, strategy_id, strategy_version)
if eligible verified label is success: trials += 1; successes += 1
if eligible verified label is failure: trials += 1
if not eligible (including unknown, denied, cancelled, reused artifact):
  excluded_count += 1
store exact contribution keyed by original event ID
on correction/tombstone:
  reverse old effective contribution
  apply new contribution (or remove)
  assert 0 <= successes <= trials
posterior = Beta(1+successes, 1+trials-successes)
mean = (1+successes)/(2+trials)
interval = 2.5% and 97.5% quantiles of posterior
if missing comparable context/sparse/stale/uncertain -> abstain
else return allowed strategy IDs ranked by score + sample counts/intervals
```
Transaction must update event, contribution, stats and cursor together. A snapshot's data watermark and state hash allow reproducible replay. Proposed policies for minimum sample and interval overlap must be chosen and evaluated on validation data. This is a probabilistic estimate, not proof of intervention effects.
## G. Required recovery outcomes
| Fault boundary | Required observed state | Forbidden response |
|---|---|---|
| goal DB commit, before Temporal start | durable start command pending | lose goal or create second ID |
| Temporal start, before command ACK | same existing workflow discovered | duplicate scheduling |
| sandbox stale worker | stale fenced result rejected; reaper cleanup | overwrite current artifact |
| approval DB commit, before signal | pending durable signal | drop approval or auto-execute |
| action dispatch, response missing | UNKNOWN, reconcile exact effect | automatic duplicate write |
| final verified outcome, outbox insert rollback | both rolled back | learner sees false completion |
| learner commit, ACK lost | duplicate ID safe; cursor unchanged | count experience twice |
| learner disconnected | operational goal completes, backlog monitored | block core on advice |
| owner cancels after branch created | PARTIAL, receipt and further action stopped | claim branch undone |
