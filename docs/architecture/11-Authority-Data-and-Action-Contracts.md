# V2 — Authority, ownership, action execution and storage
Normative P00/P03–P09/P13 additions. Read alongside HLD and 05-Data-Contracts. No shared tables with two writers. Distinguish logical ownership from physical DB role: core modular monolith has transaction-composed domain repositories, with ownership enforced by narrow repository interfaces/import tests; sensitive separate processes use distinct DB roles/schema grants. A same-process module is not a hostile isolation boundary. Use least privilege DB role and constrained transaction functions/grants for critical cross-owner atomicity. Do not merely claim SQL roles when using one shared connection pool.

## 1. Owner and command matrix
| Record family | Authoritative writer | Allowed other callers / commands (not raw writes) |
|---|---|---|
| identity/projects/memberships | Identity | Gateway validates actor/scope |
| inbox items / suggestions / channel events | Inbox | normalized adapters submit; Conversation supplies summary; owner review via scoped service |
| conversations / intent drafts | Conversation | owner creates/edits; Inbox accepts via Conversation port in same trusted transaction |
| goals / commit keys / constraints | Goals | Workflow Activity state transition request; owner scoped commit/cancel |
| plan revisions / registry snapshot refs | Plans | supervisor propose/validate/publish; models only proposals |
| tasks / dependencies / task attempts | Tasks | Runtime start/heartbeat/result and Workflow state transition requests; result fenced; no runtime DB write |
| workflow execution history, timer/signals, Activity state | Temporal | workers via SDK, no competing scheduler |
| workflow start/signal command outboxes | Workflow bridge | Goals/Questions/Policy write via owned port in same transaction; Relay manages delivery fields |
| owner_decision_requests / answers | OwnerDecisions | Workflow Activity open/expire; API authenticated answer; notifier reads safe refs |
| capability manifests/strategy catalog/model profiles | Registry / Model Gateway respectively | config operator only, review and version pins |
| selected_task_strategy | Tasks | trusted selector supplies versioned binding; Runtime reads immutable spec |
| model_usage / budgets | Model Gateway | trusted process request/reserve/settle; do not expose credentials |
| action_proposals / policy_decisions / approvals | Policy | Executor reads current policy, narrow claim/revoke protocol; owner approves exact action |
| action_ledger / action_attempts / resource_claims | Executor | Workflow invoke by ID; reconciler same owner; current approval via restricted claim transaction |
| artifacts / artifact_links | Artifact service | Runtime/Verifier/Executor register metadata through scoped port; private blobs only through authorized adapter |
| facts/documents | Memory | owner confirms/corrects, scoped retrieval |
| verified_outcomes / evidence predicates | Verification | task result and receipt refs; independent verifier computes label; corrections via trusted verification review |
| experience_streams/outbox/feed_delivery_offsets | Learning Boundary | Verification same-transaction record; learner can read sanitized feed and submit only restricted delivery ACK, no operational state access |
| advice_context_outbox / advice_observations | Buddy Shadow Observer | trusted pre-decision snapshot request (write-only, bounded); observer asynchronously consumes; planner never reads advice |
| notification_outbox / deliveries | Notifier | workflow/question/policy completion record via transactional port; adapter sends fixed owner templates |
| audit_events | Audit | trusted narrow append API; restricted retention, no update by caller |
| learner DB events, contributions, cursor, snapshots, stats | child-ai Store | sole learner transaction owner; separate DB/role/network; read-only Advice API |

Define immutable audit record (actor, source, target, reason, version, trace_id, timestamp, redacted metadata). Role permissions matrix verified with real DB integration tests: actor scope checks on API; sandbox/learner denied operational connections; runner submits result only; model gateway cannot claim action; executor role cannot rewrite goal state; core owner-specific service boundaries verified by forbidden import/writer tests. Cross-owner trusted transaction: (Inbox acceptance + Conversation draft), (Goals commit + Workflow start command), (Questions answer + Workflow signal + notification), (Policy approval/revoke + signal), (Verification outcome + Learning outbox), (Policy/Executor claim) use same operational DB transactional composition with constrained grants and narrow stored function if separate identities. Never distributed atomic claim across DBs. Record table owner, owner write methods, read roles and FK for each migration; if separating services later, design durable handoff saga first.

## 2. Canonical action and approval
Action proposal consists of trusted generated action_id, goal_id, task_id, plan_revision, project_id, actor_scope_id, schema_version, exact operation-specific payload. Resolved repo installation/repo IDs, immutable base/head SHAs and branch, artifact digest, exact PR text; no arbitrary URL/shell. Canonical JSON (RFC 8785 or documented equivalent, pin implementation and vectors) hash over immutable payload plus all binding fields. Reject duplicate JSON keys, non-finite numbers, unknown action type, unsafe branch, unscoped repo, changed base; cryptographic hash is identity binding, not authorization. Policy version and trusted current scope separately bound into approval. Store hash in proposal and immutable ledger reference/hash field; compare before dispatch/receipt and reconciliation.
Policy outcomes: DENY reason, NEEDS_APPROVAL (all protected effects), ALLOW (nonprotected bounded reads/internal computation only). Evaluation verifies authenticated scope, current goal constraints/plan revision, current flags, allowed action and repo, resource/cost limits. Approval request displays exact action and evidence; owner confirms authenticated matching action_id/hash, actor/project, policy version, expiry, expected_version. Reapproval needed for any changed content/revision/target/policy/scope. Approval never reusable on a different action. Same operation retry may use still-current claimed approval only for same immutable action ID after verified no-effect; if expired/revoked or policy changed require new authorization. Never approve voice/transcript or external message.

## 3. Action / ledger transition table (F07/F14)
| Current | Guard/event | Next / effect |
|---|---|---|
| proposal | policy denies/invalid | DENIED; audit, zero external dispatch |
| proposal | nonprotected allowed | ALLOWED_INTERNAL; authorized scoped service, no protected adapter |
| proposal | valid protected | NEEDS_APPROVAL; notify owner |
| NEEDS_APPROVAL | current exact approval | APPROVED; signal workflow; no direct dispatch from UI |
| NEEDS_APPROVAL/APPROVED | decline/expiry/revoke/plan or policy changed | DENIED/EXPIRED/REVOKED/INVALIDATED; no new dispatch |
| APPROVED | Executor fresh revalidation, available exact resource, claim atomic | ledger RESERVED; unique action ID, hash, resource key, fence, attempt row |
| RESERVED | pre-dispatch recheck valid, causal durable record | EXECUTING; dispatch typed provider only |
| RESERVED | definitive local stop before dispatch can be proven | FAILED_DEFINITE(no_effect); no call; may require new approval |
| EXECUTING | verified exact remote receipt | SUCCEEDED; immutable external_ref, receipt digest, hash, fence |
| EXECUTING | definite failure and proof no effect | FAILED_DEFINITE; classify retryable vs permanent |
| RESERVED stale | lease expired before the EXECUTING commit that every dispatch follows, so no send happened | FAILED_DEFINITE(no_effect); no dispatch; retry needs a fresh approval |
| EXECUTING stale | response loss/crash/ambiguous state | UNKNOWN; no dispatch |
| FAILED_DEFINITE retryable | fresh same action approval + retry budget + no competing/in-flight effect | new claim/attempt (fence advances), same action ID/hash; no changed payload |
| UNKNOWN | trusted reconciler claims | RECONCILING; read exact remote state only |
| RECONCILING | effect exact match | SUCCEEDED (record reconciliation evidence) |
| RECONCILING | provably absent and no possible in-flight effect | FAILED_DEFINITE(no_effect) -> may retry fresh |
| RECONCILING | insufficient proof/conflict | UNKNOWN then bounded MANUAL_REVIEW; quarantine resource; no retry |
| SUCCEEDED | duplicate execute | return receipt after scope check; never create second effect |
| terminal denied/revoked/invalidated | late approval or outdated worker | reject, no dispatch |
| any pending | cancel/kill switch | stop new dispatch, reconcile already sent effects; no automatic destructive compensation |

Ledger holds authoritative external status even if approval revoked after send. Distinguish no-effect proof from preflight not seeing object, eventual consistency or provider 404. No database atomicity across external API; document in-flight revocation window. Avoid locks over network. Record attempt before sending; same transaction locks resource key and action/approval versions in consistent order. Recheck current authorization before dispatch as close as possible; record receipt checked by fence; stale worker cannot commit. Unknown remote state terminal business REQUIRES_REVIEW with ledger UNKNOWN/MANUAL_REVIEW; do not label cancelled/complete. Provider read reconciliation by exact approved target, SHA, metadata and logical marker; if ambiguous -> manual review. No force push, merge, delete, deploy, auto issue mutation or broad write tool. For issue create/update defer writes in V2; any future write requires new action schema, policy, owner approval and gate.

## 4. Artifact storage (F14)
Artifact record: immutable artifact_id, project/scope, producing task ID, attempt ID, content SHA256, storage_key opaque generated, type, size, encryption_mode/key_id (never key material), retained_until, lifecycle state. ArtifactLink records link_type GOAL/TASK/ATTEMPT/ACTION/OUTCOME, subject ID, role (input/diff/evidence/receipt); unique(artifact_id,link_type,subject,role); scope & immutable digest verified. Executor/Verifier cannot substitute artifact without invalidating action hash/approval. Blob upload via authorized broker, verify hash/size/type; provisional PUT then DB metadata commit (orphan janitor), no successful metadata on blob failure. Download checks ACL and retention, integrity before returning. Scoped short-lived URL if needed; no public bucket. Reviewer read-only. Raw evidence from malicious fixture never rendered as HTML.
- Pilot must enforce encryption at rest (private object store SSE with approved managed key/KMS or equivalent documented encrypted backend), in transit TLS, key rotation/version mapping, backups separate key custody. Local fake may simulate encrypted metadata but P07 integration uses actual supported encrypted store in isolated environment before pilot READY. Fail closed if required encryption/key identity cannot be attested, no fallback to plaintext. Store key refs only; secret manager supplies least privilege. Test unauthorized bucket read, tampered bytes, encryption off/key unavailable, action link mismatch, restore encrypted artifact and key version. No claim of cryptographic guarantee without test.
- Cleanup: no removal during open approval, unresolved external effect, needed audit/verification or configured retention; references/hold flags protected, purge orphan with bounded grace and scoped authorization. Retention/deletion may remove sensitive blob while retain redacted digest/receipt audit per reviewed policy, explicit evidence unavailable if removed. Backup/restore validates metadata, digests, keys and reference integrity.

## 5. Nonprotected operational notifications
Notifier is not general communications agent. Trusted system sends only fixed template to verified owner channel registered by owner (in-app, phone push, optional messaging adapter), bounded redacted subject reference and state; allowlisted template/destination, rate limits, audit, no model-provided recipients/content. Operational notification exception narrowly scoped, no arbitrary messaging, external replies or privileged mutation; any general send operation deferred and would require Policy/Executor. No notification can grant approve/resume authority. Authenticated UI only. This exception must be recorded ADR A18 and tested negative. Priority owner decisions (approval/question) above errors/completion above progress; bounded progress coalescing/dropping never discards durable question/approval; fair scheduling within levels. See 12-Integration-and-Communication-Contracts.
