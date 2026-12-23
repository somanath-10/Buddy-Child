# P04 local durable workflows

P04 starts only harmless deterministic fixture tasks. PostgreSQL remains the source of goal, task, question and verification state. Temporal owns orchestration history, timers and signals. The API never starts a second scheduler. It does not run a real repository operation, activate a model provider, send notifications outside the local application, or deploy anything.

[OpenAPI snapshot](P04-OpenAPI.json) · [Migration ownership](../../migrations/buddy/OWNERSHIP.md) · [Temporal Python SDK](https://docs.temporal.io/develop/python) · [Temporal CLI release](https://github.com/temporalio/cli/releases/tag/v1.10.2)

## Run and inspect

1. Set up an isolated loopback project with the [owner fixture walkthrough](P01-Local-Access-and-Inbox.md). Instead of the basic start command, run `make dev-workflow-up`. The private Temporal server, worker and relay are separate from the API. Only the edge is exposed on the selected loopback port.
2. Use a synthetic authenticated draft as in [P02](P02-Local-Conversation.md). Explicitly commit it with an idempotency key as in [P03](P03-Local-Goals.md). In the current workflow surface, the commit and durable start command share one transaction; the old manual plan route is not active. Adding the P04 schema to previously committed P03 goals does not start them retroactively.
   The current gateway exposes authorized stock options through `GET /api/v1/goal-commit-options?project_id=…`.
   Review of a mapped fixture repository with registered criteria can be committed. Explain, empty or unsupported criteria, or unconfigured isolated tests cannot start a stock workflow. The locked draft remains editable after a 409; revise it and commit the new version. These options are not an approval or a live readiness check.
   Only an explicitly wired disposable test harness can enable isolated `tests_pass` goals; its worker must provide the matching runtime.
3. Poll `GET /api/v1/goals/{goal_id}/workflow?project_id=…` with the same authenticated owner. The canonical key `goal:<uuid>` is not itself proof that a worker has started. The response is a durable database snapshot with goal, version, and task state counts; dropped hints or a worker restart cannot change it.
4. To exercise the harmless owner-choice fixture, start the profile with `BUDDY_WORKFLOW_ASK_OWNER=true` before committing a new demo goal. When it awaits an owner choice, fetch `GET /api/v1/goals/{goal_id}/questions?project_id=…`. Answer with `POST /api/v1/questions/{question_id}/answer?project_id=…`, the question's digest and version, a valid response kind and permitted choice, and `Idempotency-Key`. An answer is not approval for an external action.
5. To cancel an open goal, POST `{"expected_version":N}` to `/api/v1/goals/{goal_id}/cancel?project_id=…`. HTTP 202 means cancellation was durably requested, not proof that work has stopped. Inspect the authoritative snapshot for the eventual outcome.

Run `make test-phase PHASE=P04` and `make test-regression THROUGH=P04` with Docker. The suite uses a disposable real Temporal service, separate killed/restarted workers, actual history replay, lost start/signal acknowledgments, and synthetic PostgreSQL data. Do not run interruption tests against a non-disposable service. See the P04 evidence report for the measured results.

## Relay recovery

Transient delivery failures get eight fast attempts. After that a command is recorded as EXHAUSTED and the relay keeps trying it in a slow lane, at most once every five minutes, so a long Temporal outage delays a command instead of losing it. A run whose START acknowledgement was lost waits about 19 minutes for it, long enough for three slow attempts. Operators can request an extra attempt at any time, and as often as needed, for its exact command UUID by running `python -m buddy.workflows.relay --redrive-exhausted <command-uuid>` inside the isolated relay service. It checks the same stable workflow and pinned run, never creates a replacement for a conflict, and does not retry rejected commands. Run it only against the intended disposable stack and exact durable command, not a guessed ID.

## Admission, finalization and replay

- Start through the relay. The workflow checks its canonical goal ID and the deterministic start-command memo before scheduling any Activity. The memo is correlation, not a credential. PostgreSQL independently admits only the exact relay-acknowledged run ID; a worker awakened before acknowledgment waits with bounded durable retries. Keep the Temporal namespace private.
- If storage is unavailable while loading a goal, the workflow repeats only that read, up to every ten minutes, until the goal's own deadline. A task delivery is repeated for up to two hours; SQL still admits at most three attempts of the task itself.
- A goal has 73 hours from its workflow start. When it reaches that limit without an owner cancel, it is not recorded as cancelled: finalization closes any open question, fences unsent actions, stops work and ends the goal FAILED, or PARTIAL if verified useful work exists (REQUIRES_REVIEW if an effect is unknown). The audit trail, including the owner console's goal audit page, shows a `goal_limit_reached` event. Migration 0035 adds that event. Runs recorded before patch `w7-goal-limit-reason-v1` replay with the earlier cancel-style finish. An owner cancel that commits first still ends CANCELLED or PARTIAL.
- If finalization storage is unavailable, the workflow retries only the idempotent finalization transaction, not verified work, for about four hours during an outage. Exhaustion records a Temporal `REQUIRES_REVIEW` result with an `UNCONFIRMED` finalization memo. This is not verified success. Once storage is available, the relay reconciles the matching terminal run into the authoritative database without starting another workflow or changing recorded evidence. Inspect the database snapshot for the resulting state.
- With migration 0022, an exact acknowledged run canceled or terminated outside Buddy is quarantined as `REQUIRES_REVIEW` rather than left occupying an open admission slot. Reconciliation keeps all completed evidence, does not record success, and never recreates or automatically retries the run. Migration 0023 also closes what the ended run left open: running attempts, unfinished tasks, open questions, and approvals for actions that were never sent. An action that may have been sent keeps its approval evidence and is reconciled separately. Continue to use Buddy's explicit cancel API for normal owner cancellation. Apply the migration before enabling this path; rollback only restores the old rule, not the state of quarantined goals.
- The bundled redacted v1 history came from a disposable interrupted-worker run. The SDK's replayer checks that the same history still drives the same decisions without dispatching Activities. Archived replay does not create a goal or grant runtime authority. Keep `buddy-goals-v1` compatible with recorded runs; patch intentional behavior changes with the Temporal SDK or drain v1 before routing starts to a new queue.

Stop only this demo with `make dev-workflow-down`. It retains named volumes so evidence and Temporal history are not destroyed. Before a non-disposable rollback, back up both stores and use a coordinated restore; do not force a destructive schema downgrade.

## Planning across worker restarts

Migration 0021 adds a workflow-worker receipt for each scoped goal revision. It
records a digest of the exact synthetic model request before inference, then
stores only the validated structured plan or a bounded failure code. It stores
neither prompts nor raw provider output. Normal publication still rechecks the
current goal version, context and policy; a receipt cannot authorize dispatch.

If publication was interrupted after the validated plan was saved, the next
worker revalidates that plan and can finish publication without another model
call. A changed input under the same revision is rejected. An unconfirmed claim
is reported as `PLAN_GENERATION_UNCONFIRMED`; while its ten-minute lease is live, retries
only recheck the receipt and never dispatch another inference. With migration 0023, one
later worker may take over a claim whose lease has passed, which can mean one more charged
model call. The overtaken worker can no longer save its result. A second lost claim ends
planning. Busy model capacity is not charged and does not use up a generation. A model
timeout, rate limit or expired usage reservation hands the claim back for one more
bounded generation instead of storing a plan rejection. Do not
delete a claim or mint an equivalent request to force a retry.
This does not replace the model gateway's separately bounded repair/fallback
policy within the original request.

For a local upgrade, drain the old workers before migrating so no old binary can
bypass the receipt on an in-flight revision. Then migrate before starting the
current service worker. Only explicitly isolated historical phase harnesses use
older test schemas. Roll back the binaries only with planning stopped; preserve
the receipt table and pending claims on rollback.
