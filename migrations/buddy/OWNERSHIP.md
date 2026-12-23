# P00 migration ownership

| Relation | Logical writer | PostgreSQL owner | Runtime grants | Foreign keys |
|---|---|---|---|---|
| `public.alembic_version` | Alembic | Local bootstrap administrator | None | None |
| `workflow_bridge.command_outbox` | Workflow Bridge via `PostgresCommandStore.append` | `buddy_workflow_bridge_owner` (NOLOGIN) | `buddy_workflow_bridge` has SELECT and INSERT | None. Opaque subject references precede their domain schemas. |

| Local identity | Operational database authority |
|---|---|
| Bootstrap administrator | Provisioning and migrations only. Credential reaches DB and migration process. |
| Gateway | LOGIN and CONNECT for its health probe. No access to outbox or migration history. |
| Workflow Bridge | NOLOGIN grant role. P00 exercises it using an explicit test role switch. No relay or workflow process consumes it at P00. |
| Executor, runtime, sandbox, learner | NOLOGIN, no operational CONNECT or object grants. Their processes and credential issuance are future phase work. |

Module boundaries in the trusted monolith use narrow owner ports, code review, and import checks. They share a process and therefore do not establish hostile process isolation. Doc 11 remains the source for future record families. Editing or dropping the P00 schema would erase durable evidence and is excluded from routine rollback.

## Downgrade policy (every migration)

Released migrations are never edited. Each new migration is one of two kinds, and says which
in its docstring and in its section below:

- **Records kept, roll forward.** A migration that creates or changes durable records
  (evidence, audit, outbox, claims, decisions, erasure markers, grants that protect them)
  refuses `downgrade()` with a `RuntimeError` naming what it preserves. Rollback means:
  stop the affected services, keep the database, restore compatible binaries, and fix
  forward with a new migration. 0001–0016, 0019, 0021, 0023–0027 and 0033 are this kind.

  forward with a new migration. 0001–0016, 0019, 0021, 0023–0027 and 0035 are this kind.
- **Objects only, reversible.** A migration that only adds or replaces indexes, functions,
  triggers or row policies, and never rewrites a record, has a `downgrade()` that removes
  exactly those objects or restores the previous definitions. 0017, 0018, 0020, 0022,
  0032 and 0034 are this kind.

A downgrade never drops a table, a column holding records, or an audit row.

## P01 access and inbox

| Relation | Logical writer | PostgreSQL owner | Gateway grants | Foreign keys |
|---|---|---|---|---|
| `identity.identities`, `identity.projects`, `identity.memberships` | Identity provisioning | `buddy_identity_owner` | SELECT | Membership actor and project |
| `inbox.inbound_events` | Inbox repository | `buddy_inbox_owner` | SELECT, INSERT, UPDATE of status and version | Project |
| `inbox.inbound_content` | Inbox repository | `buddy_inbox_owner` | INSERT | Owned event source reference |
| `inbox.quarantined_receipts` | Inbox repository | `buddy_inbox_owner` | INSERT | Original inbox event |
| `inbox.reviews` | Inbox repository | `buddy_inbox_owner` | SELECT, INSERT | Reviewing actor and composite inbox/project |
| `inbox.inbox_suggestions` | Inbox, reserved for the P02 summary workflow | `buddy_inbox_owner` | None | Inbox/project and source reference |
| `audit.audit_events` | Audit append port | `buddy_audit_owner` | INSERT | None. Stable optional references preserve audit history across operational retention. |

P01 owner roles are NOLOGIN. The gateway uses one trusted connection identity and scoped repositories. The database enforces table and column privileges. Project membership and project-specific authorization are enforced in the application. Identity seed writes run only in the bootstrap migration process with the explicit local fixture switch.

## P02 conversation and model usage

| Relation / port | Logical writer | PostgreSQL owner | Gateway authority |
|---|---|---|---|
| `conversation.conversations`, `conversation.messages` | Conversation | `buddy_conversation_owner` | SELECT, INSERT only |
| `conversation.intent_drafts` | Conversation (called by Inbox in the acceptance transaction) | `buddy_conversation_owner` | SELECT, INSERT, UPDATE of draft fields and version only; scope and provenance immutable |
| `inbox.inbox_suggestions` | Inbox | `buddy_inbox_owner` | SELECT, INSERT, UPDATE of decision fields and version only; exact same-project event/source/digest and draft binding |
| `inbox.read_inbound_body` | None (read-only scoped port) | `buddy_inbox_owner` | EXECUTE only; verifies current actor ownership, project, event status, and retention and returns only the body. No direct SELECT of raw content. |
| `model_gateway.model_usage` | Model Gateway | `buddy_model_gateway_owner` | SELECT, INSERT, UPDATE of settlement fields only; no raw prompt, output or secret stored |

New owner roles are NOLOGIN. Logical ownership is enforced by the repository and port boundaries inside the trusted process; all three domains share the scoped gateway connection identity, and suggestion acceptance uses a single database transaction. P02 migration rollback is intentionally non-destructive: retain the database and restore a compatible application deployment, rather than dropping conversation, usage, or decision history.

## P03 explicit goal commitment and immutable planning

| Relation | Logical writer | PostgreSQL owner | Gateway authority |
|---|---|---|---|
| `goals.goals`, `goals.commit_keys` | Goals | `buddy_goals_owner` | SELECT, INSERT; frozen draft version, digest, scope and source lineage, plus scoped idempotency |
| `plans.plan_revisions` | Plans | `buddy_plans_owner` | SELECT, INSERT only; revisions publish consecutively under a transaction-scoped goal lock with frozen scope and criteria |
| `tasks.strategy_selections` | Tasks publication port, revalidated against the trusted capability registry | `buddy_tasks_owner` | SELECT, INSERT only; one selection per task and logical work ID. Task/capability, registry, catalog, criteria and scope pins are bound by composite foreign keys. Agent, strategy, selector, and verification versions are immutable. |
| `tasks.tasks`, `tasks.task_dependencies` | Tasks publication port called by Plans | `buddy_tasks_owner` | SELECT, INSERT only; edges stay inside one project and plan revision |
| `tasks.task_attempts` | Reserved for Tasks execution in a later phase | `buddy_tasks_owner` | SELECT only; no attempts created by P03 |

P03 adds no outbox writes, scheduler, or worker. Committed goals are immutable scoped snapshots. Goals calls the Conversation-owned draft freeze port in the same transaction; Conversation advances the approved draft version to COMMITTED with its existing status/version grants. The migration is additive and rejects destructive downgrade. Retain the database and restore a compatible service image for rollback; do not erase goals or plan evidence.

## P04 supervised workflows and owner decisions

The migrator provisions three distinct, replaceable local LOGIN credentials. No
runtime login inherits an owner role. The historical `buddy_workflow_bridge`
grant role remains NOLOGIN and is not assigned to an application login.

| Relation / port | Logical writer | PostgreSQL owner | P04 runtime authority |
|---|---|---|---|
| `workflow_bridge.command_outbox`, `workflow_bridge.enqueue` | Workflow Bridge, called inside the goal/answer/cancellation transaction | `buddy_workflow_bridge_owner` | Gateway can execute the scoped enqueue function, not read or insert into either bridge table. Relay can read commands, never mutate them. |
| `workflow_bridge.deliveries` | Workflow Bridge | `buddy_workflow_bridge_owner` | Relay may read and update attempts, lease token, retry time, delivered time, run ID and classified error only, before ACK. Delivered rows are read-only to the relay. No direct goal/decision table access. |
| `goals.goals`, `goals.request_cancel`, `goals.managed_workflow`, `goals.workflow_run` | Goals | `buddy_goals_owner` | Gateway commits snapshots and requests cancellation through an active-owner, project, enrollment and version check. No gateway UPDATE. Worker reads enrolled goals and changes only status/version. A trigger requires the next version and stamps updated_at; older rows inherit created_at on upgrade. |
| `plans.plan_revisions` | Plans | `buddy_plans_owner` | Worker publishes validated plans and changes only status. Registry, scope and payload remain immutable. |
| `tasks.tasks`, `tasks.task_dependencies`, `tasks.strategy_selections` | Tasks | `buddy_tasks_owner` | Worker publishes tasks, edges, and selections and changes only task status/version/fence. Existing P03 publication permissions support the historical fixture surface. |
| `tasks.task_attempts`, `tasks.task_results` | Tasks | `buddy_tasks_owner` | Worker appends attempts/results; only attempt outcome, evidence reference, heartbeat, end time and error are mutable. Gateway reads. Composite keys bind the attempt and logical selection to the same task, revision, project and goal. Reuse requires an earlier result in the same goal/project. |
| `owner_decisions.questions`, `owner_decisions.answers` | Owner Decisions | `buddy_owner_decisions_owner` | Worker creates questions. Both processes use state/version compare-and-set for closure. Gateway appends immutable answers. Worker reads only answer fields needed to revalidate the persisted fact, not request or idempotency hashes. |
| `workflow_bridge.review_candidates`, `workflow_bridge.require_review` | Goals | `buddy_goals_owner` | Relay may page bounded unresolved delivered starts, inspect the exact run in Temporal, and quarantine an exact nonterminal pin. Status/version and redacted audit only; no plan/task/evidence changes. |
| `notifier.outbox` | Notifier | `buddy_notifier_owner` | Worker can append one fixed P0 owner-question reference per scoped question. No recipient, free text or transport. |

The worker also reads the identity columns needed to revalidate owner and
fixture scope, appends audit events, and uses the Model Gateway reservation
and settlement grants. Relay and worker have no raw inbox access. Each
SECURITY DEFINER port fixes the search path, uses qualified relations, has a
NOLOGIN owner and revokes PUBLIC execution.

Only new commits enqueue starts. No migration scans existing goals for work.
A start requires an active owner, the matching commit key and a goal created
in the same top-level transaction. A signal requires a managed goal and a matching
answer or cancellation in that transaction. The bridge checks PostgreSQL row
transaction IDs, not just coincident timestamps. Replays must retain the exact command binding.
Row policies prevent the worker from reading or changing unenrolled goals
and their plans, tasks, questions or notifications even if a historical ID is supplied.
Enrollment precedes relay acknowledgement, but production Activities require
the exact acknowledged Temporal run ID from the scoped `goals.workflow_run`
port before reading or changing goal records. If an ACK is lost, the relay
reconciles the original run before admitting its Activities. The worker
cannot inspect the raw outbox. Normal delivery uses attempts 1–8; an exact,
exhausted command may consume one explicitly requested ninth attempt. The
database caps the counter at nine.

For rollback stop the relay and worker, retain the database and Temporal
history, and use a compatible service build. Do not delete evidence, change
workflow IDs, replay historical goals as new work, or truncate the outbox.

## P05 exact approvals, fenced claims and synthetic effects

`0006_policy_executor` keeps every P04 command, delivery, workflow pin,
question, answer and notification. No existing goal is opted in by the
migration. `buddy_executor` remains the original unused NOLOGIN role.
`buddy_executor_service` and `buddy_fake_provider` are separate local LOGIN
identities with distinct, per-stack SCRAM credentials. The fake adapter uses
its own connection and transaction, not a role switch on the operational pool.
Both stores share a disposable PostgreSQL instance, not an atomic commit.

| Relation / port | Logical writer and SQL owner | Runtime access and binding |
|---|---|---|
| `goals.fixture_publish_requirements` | Goals, `buddy_goals_owner` | Worker inserts an opted-in managed goal once, while COMMITTED and before planning. PK/FK to goal. Worker, gateway and Executor can read. A worker restart cannot remove the requirement. |
| `goals.cancel_requested`, `goals.request_cancel` | Goals, `buddy_goals_owner` | Worker can read one managed goal’s durable cancellation bit, not the outbox. Scoped owner cancellation also accepts UNCERTAIN. A previous cancel signal survives reconciliation and prevents duplicate intent. |
| `policy.settings` | Policy provisioning, `buddy_policy_owner` | Project FK; default off, stop switch set, empty allowlist. Bootstrap seeds only on explicit local fixture opt-in without overwriting settings. No runtime write. Changes advance the policy version; old grants do not revive on re-enable. |
| `policy.action_proposals` | Policy, `buddy_policy_owner` | Worker inserts immutable action, exact bytes/hash, version pin and deadline. FKs to goal/project/actor and task/project/goal/revision. Worker and gateway can update only state/version. Grant transitions require a new matching gateway event, not a worker flag. Executor reads. |
| `policy.approvals`, `policy.policy_decisions` | Policy, `buddy_policy_owner` | Only gateway appends new approval, decline and revocation facts. Composite FK binds action, hash, actor, project and policy version. Unique version and idempotency binding per action. Worker/Executor read decision metadata, never request/idempotency hashes. Trusted services may append classified policy decisions against a proposal. |
| `workflow_bridge.enqueue`, `workflow_bridge.deliveries` | Workflow Bridge, `buddy_workflow_bridge_owner` | Existing scoped P04 function is private behind the wrapper. Only gateway enqueues. Each new approval/revoke command requires matching actor, project, goal and decision, with proposal update and new event in this transaction. Unique event FK and deferred reverse check prevent unmatched decisions. Exact command replay is idempotent. Relay cannot alter the event binding. |
| `notifier.outbox` | Notifier, `buddy_notifier_owner` | Worker appends one fixed P0 template per question or action, never both. Composite FK pins the reference to goal/project. |
| `executor.action_ledger`, `executor.action_attempts`, `executor.fences` | Executor, `buddy_executor_owner` | Only Executor reserves, advances or reconciles. Exact approval/action/hash FK. A deferred FK ties current state, attempt, approval and fence together. Attempts have unique fences and single-use approval IDs. Terminal success and receipt are immutable. Worker sees non-token ledger columns and attempts to verify effects. Gateway has no direct ledger grants. |
| `executor.resource_claims` | Executor, `buddy_executor_owner` | Only Executor acquires, quarantines and releases. Target key unique across goals. Deferred two-way action/resource/fence FK holds the target until success or definitive no-effect, including through unknown, reconciliation and manual review. |
| `fake_provider.effects`, `fake_provider.no_effect` | Fixture adapter, `buddy_fake_provider_owner` | Only provider login can read/append. One effect per action; permanent absence tombstone per action/fence. Deliberately no operational FK. No other runtime has schema access. |
| `audit.audit_events` | Audit, `buddy_audit_owner` | New allowlisted event kinds only. Executor joins gateway and worker as append-only audit callers. No provider data or credential columns added. |

All definer ports have NOLOGIN owners, qualified relations, a fixed catalog
search path, and no PUBLIC execution. `policy.lock_scope` (Goals) pins the
active project, actor, membership and settings for share, then the enrolled goal
and plan publication lock. Only this NOLOGIN owner receives the column grants
needed for those row locks. Callers lock the target before
`policy.lock_action` (Policy) locks the proposal and ordered approval facts,
then acquire the ledger. Reservation and dispatch also require all required
task evidence on the same active plan to be current at the SQL clock, with
exact attempt fences. No transaction is held over a provider call.
`policy.publish_scope_allowed` (Owner Decisions) permits a narrow veto check
without exposing question text or answers to Executor.

`executor.owner_receipt` (Policy) exposes only a digest-checked status,
attempt number and time for the exact current owner/project/action.
`policy.attempt_budget` returns only attempt count and state.
`policy.retry_allowed` verifies the current failed-no-effect attempt, budget,
version and scope before a new owner decision. These checks are not approval.
Executor independently revalidates before every dispatch. A revocation after
the final committed check cannot recall an in-flight request; reconciliation
must account for its result without compensating or blindly repeating it.

**Rollback:** stop new fake work, preserve the PostgreSQL and Temporal stores,
and reconcile in-flight or unknown attempts with a compatible P05 build.
Retain policy decisions, proof rows, quarantine and history. Destructive
downgrade is intentionally unavailable.

## P06 isolated task dispatch and independent evidence

`0007_runtime_evidence` is additive. It provisions no logins, credentials or
historical runtime work. Both tables have enrollment row policies and a
NOLOGIN owner. The trusted worker can SELECT and INSERT named columns only;
PostgreSQL supplies the timestamps. No other service role receives a grant.

| Relation / port | Logical writer and SQL owner | Binding |
|---|---|---|
| `tasks.runtime_specs` / `Execution.claim_runtime`, `Execution.running_spec`, `heartbeat` | Tasks, `buddy_tasks_owner` | Append once per attempt. Composite FKs to `tasks.task_attempts` and `tasks.strategy_selections` bind the attempt and logical work to one task, revision, project and goal. Heartbeats update only the matching active attempt, not the spec. |
| `tasks.runtime_evidence` / `Execution.resolve` | Tasks, `buddy_tasks_owner`, after independent Verification | Composite FKs to `tasks.task_results` by result/attempt and `tasks.runtime_specs` by attempt/goal/spec digest. One checked receipt per attempt. The result, check and attempt closure commit together. |

Runner and sandbox retain no login, database connection or Tasks privileges.
For actual grants, report checks and rollback see
[the P06 Tasks audit](../../docs/operations/P06-Tasks-Grants.md).

## P07 scoped memory, context, evidence and inbox reads

`0008_memory_artifacts` adds seven row-protected tables. No old goal is
enrolled or replayed, no credential is issued and no historical Tasks result
is relabeled as an Artifact or Verification outcome. The gateway and trusted
worker already have the Identity column grants used by the invoker-only
`identity.active_owner` policy predicate. The predicate rejects inactive
projects, members and identities and non-owners. These are shared service
logins: **they are not end-user identities**. The repositories authenticate
the caller, derive the scoped actor and bind both scope IDs in every query.
A process with a stolen gateway or worker credential would not be isolated
from another active owner by RLS alone.

| Relation / logical writer | PostgreSQL owner | Runtime authority and binding |
|---|---|---|
| `memory.facts` / Memory | `buddy_memory_owner` | Gateway reads scoped versions, inserts named fields and updates only supersession and one-way erasure (NULL content plus deletion timestamp). Corrections append consecutive versions in the same topic, kind, trust and FK-bound membership. Worker reads only current, unexpired, non-erased facts. |
| `goals.context_requirements` / Goals | `buddy_goals_owner` | Worker reads and inserts a durable storage-backend pin for an enrolled, COMMITTED goal before first plan publication. Goal FK. |
| `plans.context_bindings` / Plans | `buddy_plans_owner` | Worker reads and inserts the exact context digest and bounded fact-version references, not content. Composite FKs bind the enrolled requirement, goal/actor/project and plan revision/hash. Only current, unexpired same-owner/project references are admissible at insert. |
| `artifacts.artifacts` / Artifact service | `buddy_artifacts_owner` | Worker reads metadata and inserts staged intent under an actor/project membership FK. The only update grant covers state, attested mode/key reference and deletion timestamp. SQL stamps transitions and enforces the digest + artifact UUID object key, pinned backend, 15-minute staging lease and retention deadline. Gateway reads ready metadata only: unexpired, or still held or linked (0034). |
| `artifacts.links` / Artifact service | `buddy_artifacts_owner` | Worker reads/inserts immutable GOAL, TASK, ATTEMPT, OUTCOME and ACTION references. Each FK chain includes the same artifact/digest/scope, goal, producing attempt and verified Tasks result. Only one artifact per attempt and role, and one per action. Gateway reads scoped metadata only. |
| `artifacts.holds` / Artifact service | `buddy_artifacts_owner` | Worker reads/inserts irreversible audit or verification holds against the same ready artifact and membership. No runtime release or deletion. Since 0034 a new hold needs an unexpired artifact, or one a hold or link already keeps. |
| `artifacts.catalog_entries` / Artifact service | `buddy_artifacts_owner` | Worker reads/inserts immutable package or tool coordinates after the trusted catalog broker checks bytes and digest. FK to artifact, scope and SHA. Gateway reads scoped provenance. A catalog record alone is not an evidence hold. |
| `inbox.inbound_events` / Inbox; `audit.audit_events` / Audit | `buddy_inbox_owner`; `buddy_audit_owner` | Existing grants unchanged. Adds only attachment-free local issue polling with project-bound source identity; no direct public issue delivery. The typed append port adds classified memory, artifact and denied-source-write events, not content. |

An OUTCOME link here references `tasks.task_results.id`, not a new success
label or learner trial. Insert checks run as the worker with existing
managed-goal policies. They require a current verified result, matching
completed attempt/fence, and either P06's independently verified patch digest
or the P05 fixture's canonical evidence digest. ACTION additionally requires
the exact persisted proposal, payload SHA and recomputed action hash. No
new ledger, policy, raw runtime evidence or provider grants are issued.

Links and holds have a foreign key to the **ready** lifecycle state. This
blocks a concurrent retirement even after expiry and conservatively preserves
all linked evidence, including open approvals and unresolved actions. Since
0034, a held or linked artifact also stays readable for as long as the hold or
link exists; an unkept artifact still becomes unreadable at `retain_until`. Retention can purge unreferenced stale stages and expired,
unheld catalog bytes; it records the deletion rather than deleting rows.
There is intentionally no automated release of verified evidence in P07.
No artifact or fact access is granted to relay, Executor, provider, runtime,
sandbox or learner.

A proven no-effect retry preserves every P05 eligibility check. Only the worker
can use the eligibility result from `policy.can_reopen_retry` to reopen owner
review. The original typed approval transition still uses `policy.retry_allowed`.
For a context-pinned goal it requires a committed WAITING_OWNER state, so a
new owner approval cannot reach Executor while the previous RUNNING release is
still in effect. The scoped Goals predicate exposes that single readiness bit
only to the NOLOGIN Policy owner. Neither new function mutates or dispatches
anything. The PostgreSQL permission and upgrade checks are in
[`test_p07_storage_grants.py`](../../tests/security/test_p07_storage_grants.py).

**Rollback:** stop context-enabled workers and cleanup jobs. Preserve the
database, private blob store, separate compatible key versions and workflow
history together. Do not resume pinned goals on a build lacking these guards.
Restore a compatible deployment, not a destructive downgrade.

## P08: protected synthetic Git publication and independent outcomes

Revision `0009_github_publication` is additive for existing work. The original
P05 approval IDs, canonical payloads, retry limits, ledger fences, resource
claims and P07 evidence links are retained. All new relation owners are NOLOGIN.

| Relation | Sole writer / PostgreSQL owner | Readers and binding |
|---|---|---|
| `goals.github_publish_requirements` | Goals via workflow worker / `buddy_goals_owner` | Worker, gateway and Executor can detect the immutable mode on managed goals. References the P07 context pin. Only a committed, unplanned test goal can enroll, never a P05 publication. |
| `policy.action_proposals` | Policy via existing grants / `buddy_policy_owner` | As in P05. The generated discriminator is part of the unique goal + revision + task + operation key; the branch and PR each have their own exact approval and hash. |
| `artifacts.github_actions` | Artifact service via attached proposal trigger / `buddy_artifacts_owner` | Only the worker and NOLOGIN receipt writer read it. FKs pin the exact action hash, actor/project/task, reviewer result + attempt, ready diff link and, on a PR, that artifact's prior branch receipt. No replacement of P07 links. |
| `executor.github_receipts` | Executor via successful ledger transition trigger / `buddy_executor_owner` | Worker and restricted NOLOGIN functions. The exact approved action link, SHA, provider marker, action hash, fence and receipt digest are immutable. Gateway uses active-owner projections only. |
| `verification.verified_outcomes` | Verification via transaction-composed workflow repository / `buddy_verification_owner` | Worker inserts and reads scoped immutable records; authenticated gateway uses `verification.owner_outcomes` and `verification.owner_receipts` only. One original per logical work and selection. Exact final attempt, rule, optional result, evidence refs and reuse checked. No independent test failure is inferred from generic invalid evidence. |
| `fake_provider.github_bases`, `fake_provider.github_effects` | Operator-seeded synthetic base; closed provider adapter appends effects / `buddy_fake_provider_owner` | `buddy_fake_provider` reads and inserts effects only; `buddy_fake_reader` reads only these two synthetic tables. Immutable physical repository + branch or head/base key, independent provider transaction, no operational FK or service access. No real GitHub accounts or keys. |

`policy.github_proof(project,actor,goal,revision)` runs with a fixed catalog
search path under the NOLOGIN Tasks owner. Its restricted metadata reads join
the active owner, exact scoped plan, managed-key context, both still-current
task fences, sealed replay inputs and outputs, canonical evidence digests and
four ready artifact links. A Plans trigger stores a conservative fingerprint
of the active Memory ID/version set on Git context binding. The proof rechecks
this value under the Memory advisory lock, without giving Tasks or Executor
access to fact contents. A newly added, expired, corrected or removed scoped
record blocks a new send, including after an owner decision. The projection
returns only reviewer proof identifiers, pins,
the earliest deadline and the matching branch receipt reference. Neither
gateway nor Executor gains table access to private runtime dispatch specs,
runtime evidence or storage credentials. The workflow still verifies encrypted
bytes, and Verification performs independent provider read-back. Scope,
settings, version, expiry, latest plan, approval and budget are rechecked on
both reserve and dispatch. The original physical claim and deferred held-key
FK keep unresolved effects locked through reconciliation or quarantine.
Unknown Git effects cannot be blindly retried. Provider effects do not vanish
when owner scope or authorization changes.

Rollback: disable synthetic publication and new dispatches, preserve the
operational DB, provider fixture, private object data, key versions and
workflow history; reconcile pending sends before resuming only on a compatible
build. There is no destructive downgrade or live deployment step. See
[`test_p08_schema.py`](../../tests/security/test_p08_schema.py).

## Workflow recovery (0023)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `workflow_bridge.deliveries.attempts` | Workflow Bridge / `buddy_workflow_bridge_owner` | Grants unchanged. The count may pass eight; attempts after the fast budget are the slow lane or an operator redrive. |
| `plans.generation_claims` | Plans / existing owner | Adds `generation_no` (at most 2) and `claimed_at`. The workflow worker may update only these and `shadow_as_of`; it cannot delete a claim or change its input digest. |
| `executor.validate_transition` | Executor trigger | Adds `MANUAL_REVIEW` to `SUCCEEDED` or non-retryable `FAILED_DEFINITE`. No path leads from `MANUAL_REVIEW` back to a send. |
| `notifier.finish_delivery`, `notifier.reopen_approval` | Notifier / `buddy_notifier_owner` | Three tries spread over about ten minutes. The workflow worker may announce a second approval of the same action once. |
| `tasks.close_for_review`, `owner_decisions.close_for_review`, `policy.close_for_review` | Each domain's own owner | EXECUTE for `buddy_goals_owner` only, because `workflow_bridge.require_review` runs as that role. It gains no table access. |

**Rollback:** stop the relay, workers and Executor, then restore the previous binaries. The
downgrade is refused, to preserve delivery counts, claims and settled effects. Drain open
workflows first: older code cannot replay histories that contain the new patch markers.

## Owner lists, suggestion renewal and expired text (0024)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `conversation.release_draft_claim` | Conversation / `buddy_conversation_owner` | Gateway EXECUTE only. Deletes one exact project, actor and draft claim that has neither a draft nor a recorded failure. Called when the attempt ended without a model outcome: capacity busy (no provider dispatched), a database or unexpected error, or a cancellation. The gateway still has no DELETE on `conversation.draft_request_keys`. |
| `inbox.inbox_suggestions` | Inbox / `buddy_inbox_owner` | Grants unchanged. Adds the terminal, undecided `EXPIRED` status. A partial unique index allows one non-expired suggestion per message, so accepted or dismissed messages cannot be summarized again. |
| `inbox.redact_expired_text` | Inbox / `buddy_inbox_owner` | `buddy_retention_service` EXECUTE only. Past `retain_until` plus one minute, clears message content, sender display and suggestion summaries, and stamps `inbound_events.text_redacted_at`. Keeps identifiers, digests, versions, attachment references and every FK target. |
| `audit.audit_events` | Audit / `buddy_audit_owner` | Adds `inbox_text_expired`. The Inbox owner role receives column-limited INSERT for the function above, no SELECT. |
| `goals_owner_recent`, `inbox_project_recent`, `intent_drafts_owner_recent`, `inbox_text_due` | Indexes only | No grants. Queries stay correct without them. |

`buddy_retention_service` is a LOGIN with no table access and no other function
grant. Its process, `buddy.retention.worker`, uses bounded batches, the database
clock and `SKIP LOCKED`, and logs counts only. The schedule never changes
conversation messages or drafts. Expired memory
facts keep their existing owner-run cleanup. Artifact cleanup is not included: it needs an object-store client and the scoped worker identity.

**Rollback:** stop the `retention` service first. Erased text cannot be restored
except from a backup. The downgrade is refused, to preserve suggestion history and
redaction stamps; an older gateway cannot read an `EXPIRED` row as live because its
`expires_at` has passed.

## Verified failures, feed lineage and operators (0025)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `verification.failure_evidence` | Verification / `buddy_verification_owner` | Workflow worker SELECT and column-limited INSERT under row-level security. Append only; a trigger requires the live attempt and its exact sealed specification. |
| `verification.verified_outcomes` | Verification | Adds the `failure` label, which requires matching failure evidence. Unrun criteria stay unknown. |
| `learning.cursor_matches` | Learning / `buddy_learning_owner` | Feed EXECUTE only. Returns a boolean for one enrolled stream. |
| `learning.operator_actions` and the operator functions | Learning / `buddy_learning_owner` | `buddy_learning_operator` (NOLOGIN) has EXECUTE only and no table access. Every applied action records its approval ID. |
| `shadow.requests.attempts` | Shadow / `buddy_shadow_owner` | A diagnostic ends as `INVALID` after five lost leases. |
| `observability.fleet` | Monitoring | Adds unenrolled streams and counts every stopped relay command. Aggregates only. |

The learner's own database adds `migrations/child_ai/0005_release_lineage.sql`, which binds a
release to a dataset that rebuilds the exact model.

**Rollback:** disable the operator role and restore the previous binaries. The downgrade is
refused, to preserve failure evidence and the operator audit.

## Owner release and on-request erasure (0026)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `policy.target_releases` | Policy / `buddy_policy_owner` | Gateway writes only through `policy.authorize_release`. Executor SELECT. Binds the exact action hash, attempt, owner and policy version, and expires after an hour. |
| `executor.action_ledger.released_by` | Executor / `buddy_executor_owner` | Executor UPDATE. A trigger rechecks the live decision, the ended goal and the active owner. State stays `MANUAL_REVIEW`, and no edge leads out of a released row. |
| `executor.action_ledger.held_key` | Derived | Rebuilt so that a released row no longer has to hold its target. |
| `goals.has_ended` | Goals / `buddy_goals_owner` | EXECUTE for the Policy owner and Executor. Returns a boolean. |
| `conversation.erase_messages`, `conversation.erase_drafts` | Conversation / `buddy_conversation_owner` | `buddy_retention_service` EXECUTE. Used only by `--erase-conversations --apply`, never by the schedule. |

**Rollback:** stop the Executor and restore the previous binaries. The downgrade is refused, to
preserve release decisions and erasure records. Erased text can only come from a backup.

## Edits after an erasure (0027)

`conversation.mark_new_text` is a trigger owned by `buddy_conversation_owner`. It clears
`text_erased_at` when new text is written to an erased draft, so the next erasure includes it.
No role gains a grant. **Rollback:** restore the previous binaries; the trigger is harmless to them.

## Notification read audit (0028)

`notifier.owner_read` keeps its signature, owner (`buddy_notifier_owner`) and Gateway EXECUTE
grant. The call that first sets `read_at` also writes one `notification_read` audit event; a
repeated read writes nothing. `buddy_notifier_owner` gains schema USAGE and column-limited
INSERT on `audit.audit_events`, no SELECT. **Rollback:** restore the previous binaries; the
gateway code is unchanged. The downgrade is refused, to preserve the audit records.

## Workflow review reasons (0030)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `goals.review_reasons` | Goals, only through `workflow_bridge.require_review` / `buddy_goals_owner` | No runtime grants. One row per quarantined goal: the exact run ID, the closed reason (`UNCONFIRMED`, `FAILED`, `TIMED_OUT`, `CANCELED`, `TERMINATED` or `NOT_FOUND`) and the trace ID of its `goal_finalization_unconfirmed` audit receipt. |
| `workflow_bridge.require_review` | Goals / `buddy_goals_owner` | Grants unchanged. Also accepts `NOT_FOUND`, a delivered run that Temporal no longer has, but only once its delivery is older than 96 hours, longer than any run can live. The relay asks only after three sightings over ten minutes. |

**Rollback:** restore the previous binaries. The downgrade restores the 0023 function; quarantined
goals and recorded reasons stay as review evidence.

## Row security on claim tables (0032)

`conversation.draft_request_keys` (0019) and `plans.generation_claims` (0021) now enable
row-level security with the same role policies as their siblings: the gateway (the only
grantee of draft request keys) keeps `gateway_access`, and the workflow worker (the only
grantee of generation claims) sees only claims for goals it manages. The SECURITY DEFINER
claim functions run as the table owner and are unaffected. No role gains a grant.

These policies, like the 0005 gateway policies, are role-level, not owner-level: the
gateway's single connection identity still relies on the application's project-scope
checks. Owner-level isolation in the database would need a per-request actor setting (for
example a transaction-local `SET LOCAL buddy.actor_id`) and policies on every gateway
table; that is a design change for a later phase. The owner has settled that per-owner
row security is planned as that later phase, not added piecemeal now.
**Rollback:** the downgrade drops only these two policies and disables row security; no
records are touched.

## Draft claim lease (0033)

| Relation or port | Logical writer / PostgreSQL owner | Gateway authority |
|---|---|---|
| `conversation.draft_request_keys` | Conversation / `buddy_conversation_owner` | Adds `attempt_id` and `lease_until`; the gateway gains INSERT and UPDATE of those two columns only (still no DELETE, no UPDATE of the key, digest or draft ID). A keyed attempt leases its claim for 300 seconds (`DRAFT_CLAIM_LEASE_SECONDS`). A retry of the same request may take over an expired lease whose draft was not committed: same draft ID, new attempt ID. Committing the draft, recording a model outcome and releasing all require the current attempt ID, and the commit clears the lease in the draft's own transaction, so an attempt that was taken over cannot commit. A settled claim has no lease. Check: a lease names its attempt. The upgrade leases claims that had neither a draft nor a recorded outcome from their `created_at`. |
| `conversation.release_draft_attempt` | Conversation / `buddy_conversation_owner` | Gateway EXECUTE only. Like `release_draft_claim` (0024), but deletes the claim only for the attempt that holds its lease. Current gateway code calls this one; `release_draft_claim` keeps its grant for binaries from before 0033. |

**Rollback:** restore the previous binaries; they ignore the new columns, and a claim they
write has no lease, so it stays pending as before. The downgrade is refused, to preserve the
claims and their leases.

## Readable kept evidence (0034)

| Port or relation | Logical writer / PostgreSQL owner | Runtime grants and constraints |
|---|---|---|
| `artifacts.retained_evidence(artifact, actor, project)` | Artifact service / `buddy_artifacts_owner` | SECURITY DEFINER, `search_path=pg_catalog`, no PUBLIC EXECUTE. EXECUTE for the gateway and the workflow worker only. Returns one boolean: whether that exact artifact, actor and project has a hold or an evidence link. It returns no row, and gives no role a grant on `artifacts.holds`. |
| `artifacts.artifacts` policy `readable_artifacts` | Artifact service / `buddy_artifacts_owner` | The gateway's restrictive read policy now shows a ready artifact before `retain_until`, or after it while `retained_evidence` is true. Grants unchanged. The service query applies the same rule to the worker. |
| `artifacts.guard_hold()` trigger on `artifacts.holds` | Artifact service / `buddy_artifacts_owner` | SECURITY DEFINER, `search_path=pg_catalog`, no EXECUTE grant. Refuses a new hold once `retain_until` has passed unless a hold or link already keeps the artifact, so a late hold cannot make an expired artifact readable again. |

The owner chose to keep held or linked evidence readable for as long as it is kept (E-M7,
option A), instead of a fixed 30-day readable life. Holds and links have no runtime release,
so such evidence stays readable until a later, reviewed release exists. An artifact with no
hold and no link, such as an unheld catalog record, still becomes unreadable at
`retain_until` and remains eligible for the manual cleanup. Cleanup of facts and artifacts
stays manual until production retention windows are set. **Rollback:** restore the previous
binaries; the downgrade drops the hold trigger and its function, restores the 0008 policy and
drops `retained_evidence`. No records are touched.

## Goal limit reason (0035)

The audit event list gains `goal_limit_reached`, written by the workflow worker's existing
column-limited audit insert when a goal reaches its 73-hour limit without an owner cancel.
`audit.owner_goal_page` keeps its signature, owner (`buddy_audit_owner`) and Gateway EXECUTE
grant; it and the partial index `owner_console_audit_goal_events` now include the new event.
No role gains a grant. **Rollback:** restore the previous binaries; the old console code would
refuse a page that holds the new event, so keep the new gateway with this schema. The
downgrade is refused, to preserve the audit records.
