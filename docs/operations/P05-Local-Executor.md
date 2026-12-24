# P05 local exact approvals and fake executor

P05 has **no live provider or repository write**. The explicitly enabled fixture publishes only to an isolated synthetic store. The gateway and workflow worker never call the provider directly. The separate Executor accepts only an immutable action ID through its private queue and rechecks current authority before dispatch.

[OpenAPI snapshot](P05-OpenAPI.json) · [Action contract](../../contracts/action.schema.json) · [Approval contract](../../contracts/action-approval.schema.json) · [Migration ownership](../../migrations/buddy/OWNERSHIP.md)

## Walkthrough

1. Configure a fresh disposable Compose project, synthetic owner, unused loopback port, and private local env file as in the [P01 walkthrough](P01-Local-Access-and-Inbox.md). Run `make dev-fake-executor-up` to explicitly enable the closed P05 fixture. Ordinary `make dev-workflow-up` does not enable fake publication or an Executor.
2. As synthetic owner A, create a `DRAFT` for the allowed demo repo without deployment, then commit it exactly once as in the [P03 and P04 walkthroughs](P04-Local-Workflow.md). The worker verifies the prerequisite fixture tasks first. If you also enabled the P04 question fixture, its answer does **not** approve an action.
3. Read `GET /api/v1/goals/{goal_id}/actions?project_id=…`, then preview the exact candidate at `GET /api/v1/actions/{action_id}?project_id=…`. Match its operation, project, scoped target and digest. Don't send an approval if anything differs.
4. On this disposable fixture only, POST a new owner event to `/api/v1/actions/{action_id}/approval?project_id=…` with an `Idempotency-Key`. Use schema version 2, a fresh `approval_id`, the preview's action/project/actor IDs and exact `action_hash`, its `policy_version` and `version` as `expected_version`, `decision: "approve"` or `"decline"`, and an expiry no later than the preview's. Retrying the same key and body returns the same decision; changing the immutable binding must not authorize execution.
5. Follow `GET /api/v1/actions/{action_id}/receipt?project_id=…` and the scoped goal workflow snapshot. HTTP 202 acknowledges the owner's decision, not the fake effect. Only the verified matching receipt proves an effect. UNKNOWN or REQUIRES_REVIEW must not be shown as success or as a safe automatic retry. A revoke call uses `/actions/{action_id}/revoke`, a distinct event ID, and the current version with `decision: "revoke"`. The revoke is accepted even while a send runs. Its 202 reply adds `effect_state`, read from the Executor ledger in the same transaction and under the same action lock the Executor takes before a send: `NOT_STARTED` (no send started; a reserved one rechecks the approval and cannot start), `FAILED` (an earlier send failed with no effect; none will start), `EXECUTING` (the send had already started), `SUCCEEDED`, or `UNKNOWN` (the effect is not known, or the receipt could not be read). The web console and the mobile app show it, for example "Approval revoked, but the send had already started; check the receipt." A retry with the same key and body returns the same decision with `effect_state` read again, so it may show a send that has moved on since. Approve and decline replies do not carry the field.

Run `make test-phase PHASE=P05` and `make test-regression THROUGH=P05`. The gate suite uses distinct PostgreSQL roles, a private Temporal queue, and only local synthetic data to check policy denials, commit-then-timeout, bounded reconciliation, one effect under contention, and exact approval invalidation. A revoke or kill switch blocks dispatch before the final EXECUTING commit. After that commit, revocation can race dispatch or adapter acceptance; record the observed outcome rather than assuming cancellation. Only proved no-effect, a fresh exact approval and an available attempt budget permit retry.

Stop the isolated profile with `make dev-fake-executor-down`, keeping its named volumes. Reconcile outstanding UNKNOWN state instead of retrying or deleting its ledger. No production checkout, deployment, or credential is required for this walkthrough.

## Recovery after an outage

The workflow may ask the Executor about the same action more than once. The Executor's ledger
still permits one send per approval: when a ledger row exists it returns that row's state and
never sends again.

- **Target in use.** Another action holds the target. The workflow waits (15 seconds, rising to
  five minutes) and asks again. The approval, its expiry and the goal are rechecked each time.
- **Executor offline.** If no ledger row exists, the Executor never took the action, so it can
  be asked again.
- **Provider unreachable.** A read that gets no answer does not count towards the two reads
  allowed before `MANUAL_REVIEW`. Only a real answer does.
- **Goal already ended.** The Executor process rereads unresolved actions of ended goals about
  once a minute, backing off to once an hour. Proof of the exact effect settles the record and
  frees the target. It has no way to send. If the provider has still not answered an hour after
  the attempt started, the action moves to `MANUAL_REVIEW` so that the owner can act.

To reread one action immediately, run this in the isolated Executor service:

~~~sh
python -m executor.worker --recheck <action-uuid>
~~~

For GitHub, "not found" is never proof that a lost send cannot still land. Without a matching
receipt the target stays quarantined and needs independent manual review.

## Release a stuck target

When proof will never come, the owner can free the target for other work.

1. Wait until the goal has ended and the action has been in `MANUAL_REVIEW` for one hour.
2. Look at the target yourself.
3. In the web console, open the action and choose **Release target**. The API is
   `GET` and `POST /api/v1/actions/{action_id}/release?project_id=…`.
4. The Executor reads the provider once more. Proof still wins. Otherwise it frees the target
   within about a minute. If the provider does not answer, it keeps trying for 30 minutes and
   then relies on your own check.

A release is not an approval. It lasts one hour, covers one exact attempt, and never sends,
undoes or confirms anything. The action stays `MANUAL_REVIEW`. The mobile app does not offer it.
