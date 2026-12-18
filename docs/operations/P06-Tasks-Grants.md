# Isolated fixture: Tasks grants and receipt checks

Revision `0007_runtime_evidence` adds two tables; it does not change an existing
task, approval, result, login or grant on an older table. It does not activate a
worker, sandbox, publication or live provider.

| Identity | New access |
|---|---|
| `buddy_tasks_owner` | Owns both tables. No application login. |
| `buddy_workflow_worker` | Trusted Tasks repository: read and column-limited insert on rows enrolled through `goals.managed_workflow`. No update, delete, truncate or setting server timestamps. |
| `buddy_runtime`, `buddy_sandbox` | No login, database connect, Tasks schema usage or credentials. No direct heartbeat, selection, task or result writes. |
| Gateway, relay, Executor, fake provider, learner, PUBLIC | No access to either new table. No generic HTTP report endpoint. |

PostgreSQL isolates identities. Within the trusted worker, Tasks alone owns
attempts and the verifier alone performs the second check. This is an internal
code boundary, not separate SQL identities for each Python function. A compromised
worker or database administrator is outside the runner isolation guarantee.

## How to read a run

1. In the same transaction as claiming a task, Tasks binds the exact revision,
   project, logical work, pinned strategy selection, attempt, fence, task version,
   registry, role, inputs, image, environment, tools and limits in
   `tasks.runtime_specs`. The canonical spec digest is unique per dispatch.
   Its database-clock deadline is at most 20 seconds from issuance; the shorter
   execution timeout still applies. Cleanup may read a stale spec, not renew it.
2. The trusted Activity forwards heartbeats. Tasks checks active goal, revision,
   current version/fence, attempt, digest and lease expiry. Redelivery creates a
   new fence rather than overwriting the old spec. A Reviewer requires a verified
   Builder result for the same image and exact patch in its own goal and revision.
3. A runner report, even one matching every expected hash, is not a receipt.
   Verification repeats the fixed calculation in a separate launch. Tasks accepts
   only a receipt for this exact dispatch, not a runner-provided success flag. It
   writes the independently checked digests, test exit codes and turn count in
   `tasks.runtime_evidence` alongside the task result in one transaction. No raw
   patch, tool output or model transcript is stored in these tables.
4. Reload reconstructs each spec from its selection and verifies the stored proof
   in dependency order. A missing, expired or corrupted parent invalidates the
   dependent proof. No legacy fake evidence or cross-revision reuse can satisfy
   this path. P05 fake publication is not a runtime permission.

Run `make test-gate GATE=P06-T09` with the pinned test tooling and local Docker
engine. The grants test assumes the existing NOLOGIN identities only inside
disposable transactions, checks actual denied statements, then exercises each
trusted login. The report tests use a verifier test double with a real PostgreSQL
worker to isolate receipt handling; physical launch tests are separate. A
populated P05 upgrade test rechecks historical results after a repeated upgrade.

Rollback: stop the opted-in worker and preserve the database and evidence;
do not delete attempt history or downgrade the schema. Existing historical
fixture paths need neither table. Do not grant database access to a runner to
work around a failed lease or receipt check.
