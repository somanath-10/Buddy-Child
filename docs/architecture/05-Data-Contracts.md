# Data ownership, storage and API contracts
## Logical schemas
PostgreSQL operational database (explicit owner schema/repos and separate role/grants for separate processes (doc 11)); dedicated learner DB, role and credentials. Temporal persistence separate. Object storage is private. Use transactional modules and migration history. Use UUIDs, FK constraints within owned DB, UTC timestamptz, monotonic aggregate version, UNIQUE for logical dedup. Keep references not raw secret-bearing payload in workflow history.
| Table | Owner | Core fields and constraints/indexes |
|---|---|---|
| identities, projects, memberships | identity | owner_subject, project_id, role, status, version; unique(subject,project_id) |
| inbound_events | inbox | provider, channel, source_account, external_id, project_id, digest, data_ref, status, received_at; unique(provider,channel,source_account,external_id) |
| inbox_suggestions | inbox | suggestion_id, inbox_id, source_summary_version, project, status, version, accepted_draft_id unique, acceptance digest/time/actor |
| conversations, intent_drafts | conversation | owner/project, draft text_ref, intent, constraints, criteria, version, status, source_suggestion_id unique nullable, source provenance |
| goals | goals | goal_id, project_id, owner_id, draft_id unique, goal_type, scope, criteria, status, version, deadline |
| goal_commit_keys | goals | actor_id,key unique scoped by operation, request_digest, goal_id; mismatch → conflict |
| plan_revisions | plans | goal_id, revision unique, schema_version, validated graph ref/hash, registry snapshot, strategy catalog version, scope/criteria digest |
| tasks, task_dependencies | tasks | task_id, goal_id, revision, capability_version, state, required, input/output refs, version; index goal/state; DAG check |
| task_attempts | tasks | attempt_id, task_id, attempt_no unique, fence, status, evidence_ref, started/ended |
| selected_task_strategy | tasks | selection_id, logical_work_id, task/goal/version, strategy ID/version, selector version, catalog/registry/verification-rule/criteria/context digest; unique(logical_work_id) |
| owner_decision_requests | owner_decisions | question_id, goal/task/project/revision, kind, choice IDs, text_ref, digest, state/version, expiry |
| owner_decision_answers | owner_decisions | question_id unique, actor, digest, response kind, answer_ref/choice, committed_at, idempotency key |
| workflow_start_commands | workflows | goal_id unique, workflow_id unique, status, retry_at; durable relay |
| goal_signal_commands | workflows | signal_id unique, goal_id, question_answer_ref / approval_ref / cancellation ref, delivery state |
| model_usage | model_gateway | request_id unique, goal/draft/task ref, purpose, trusted caller/agent/profile/version, data policy, model/provider/version, reservation, token/usage, cost integer minor units + currency, duration/status |
| goal_budgets | model_gateway | goal or draft ID unique, currency, limit/reserved/spent; check nonnegative, atomic reserve |
| action_proposals | policy | action_id unique, goal/task/project/actor, immutable canonical payload, hash, policy_version, decision, version |
| approvals | policy | approval_id, action_id, hash, owner, project, policy_version, expires_at, revoked_at, claim state |
| action_ledger / action_attempts | executor | action_id unique, immutable proposal_hash, fence, resource_key, external_ref, status, receipt ref; attempts unique(action_id,number) |
| resource_claims | executor | resource_key unique, action_id, fence, status, quarantine reason; lock order per doc 10 |
| artifacts | artifact_service | artifact_id, content hash, opaque storage_key, project/task/attempt, type, size, encryption_mode/key_ref/expiry |
| artifact_links | artifact_service | artifact_id, scope, link_type, subject_id, role; unique(artifact_id,link_type,subject_id,role) |
| verified_outcomes | verification | outcome_id, logical_work_id, selection_id, final attempt/evidence refs, rule version, test/criteria/security predicates, label, eligibility/exclusion reason, verified_at; unique(logical_work_id,selection_id) |
| outcome_corrections | verification | outcome_id, revision, reason, reviewed evidence/label, tombstone flag; unique(outcome_id,revision) |
| facts / documents | memory | fact_id, scoped owner/project, provenance ref, trust_level, freshness, version; vector indexing optional |
| audit_events | audit | event_id, scope, actor, type, target_id, timestamp, redacted metadata, trace_id |
| experience_streams | learning_boundary | opaque stream_id, authorized consumer mapping, next_committed_seq, retention_floor |
| experience_outbox | learning_boundary | event_id globally unique, stream_id, seq, canonical sanitized payload/hash/version, outcome_id_internal, kind, correction_revision; unique(stream_id,seq), unique(outcome_id_internal,kind,correction_revision) |
| feed_delivery_offsets | learning_boundary | consumer_id, stream_id, through_seq, event_id/digest; unique(consumer_id,stream_id) |
| notification_outbox | notifier | notification_id unique, project, subject/version, priority, verified owner channel, template ID, state/retry_at; unique(channel,subject,version,template) |
| experiences | child_ai | event_id unique, stream_id, seq, payload_hash, schema version, typed fields, effective outcome |
| ingestion_cursor | child_ai | stream_id unique, last_contiguous_seq, updated_at; gaps tracked |
| contributions | child_ai | source event ID unique, context/strategy key, active outcome, correction version |
| strategy_stats | child_ai | context_key incl selector/rule versions, strategy_id,strategy_version, version key, trials/successes, checks 0<=success<=trials |
| learner_snapshots | child_ai | version, training_data_watermark/hash, state_ref, eval_ref, status |
| advice_context_outbox | buddy_shadow_observer | context_id unique, sanitized context, as_of, correlation, state, expiry |
| advice_observations | buddy_shadow_observer | context_id, advice_id unique, model version/watermark, strategy IDs/scores, observed_at, late/evaluation eligibility, opaque outcome correlation |

For action claim involving both policy and executor schemas use a tightly scoped trusted transaction/function with grants, not arbitrary cross-module update privileges. Separate DBs would require a dedicated claim protocol and redesign. Per-stream event seq must reflect committed order: allocate under stream lock in same transaction, not a global auto-increment high-water cursor ignoring uncommitted earlier IDs. Learner pulls per-stream ordered feed by its durable cursor; buffers/retries gaps; narrow ACK is delivery metadata only. Use at-least-once delivery, dedup and replay; no distributed atomic commit with learner.
## Public REST API
All under /api/v1, scope checked. HTTP 400/422 validation; 401 unauth; 403 forbidden (or deliberate 404 for inaccessible ID); 409 conflict or stale version; 429 backpressure; 503 dependency unavailable; 202 async accepted. GET never mutates.
| Method + route | Introduced | Request / response |
|---|---|---|
| GET /health/live, /health/ready | P00 | liveness / dependency readiness, no sensitive info |
| GET /me, /projects | P01 | authenticated actor / scoped list |
| POST /webhooks/{provider} | P01 | verify signature/size/replay; 202 inbox ref only |
| GET /inbox | P01 | scoped cursor list |
| POST /inbox/{id}/review | P01/P02 | dismiss or prepare bounded suggestion; no committed goal |
| GET /inbox/{id}/suggestions | P02 | scoped suggestions |
| POST /suggestions/{id}/decision | P02 | accept/dismiss, expected_version, Idempotency-Key; draft_id only on accept |
| GET /intent-drafts/{id} | P02 | scoped draft/provenance |
| POST /conversations/{id}/messages | P02 | text or transcript; assistant response and draft if applicable |
| POST /intent-drafts | P02 | project + owner words; structured intent / clarify |
| POST /goals | P03 | draft_id, expected_version, Idempotency-Key; goal_id/status |
| GET /goals/{id}, /goals/{id}/tasks | P03 | status / scoped paginated tasks and evidence |
| POST /goals/{id}/cancel | P04 | expected_version; durable request, not immediate rollback |
| GET /goals/{id}/workflow | P04 | safe projection, last_updated, task progress |
| GET /goals/{id}/questions, /questions/{id} | P04 | current scoped question and digest/version |
| POST /questions/{id}/answer | P04 | answer/choice/decline, expected_version/digest and key; durable response signal, never approval |
| GET /actions/{id} | P05 | immutable sanitized exact proposal, hash, decision, expiry |
| POST /actions/{id}/approval | P05 | expected_version, hash, decision; audited, durable signal |
| POST /actions/{id}/revoke | P05 | owner explicit revocation; status shows in-flight uncertainty; the reply's `effect_state` (NOT_STARTED/FAILED/EXECUTING/SUCCEEDED/UNKNOWN) says what the send had done when the revoke committed |
| GET /artifacts/{id} | P07 | scoped metadata or controlled download |
| GET/POST /projects/{id}/facts | P07 | scoped memory display and approved facts |
| GET /projects/{id}/issues | P07 | approved repo issue reads; untrusted ingress/suggestion only |
| GET /goals/{id}/verification | P08 | evidence refs, verified result/action receipt |
| GET /goals/{id}/learning-summary | P10 | shadow observations, no direct learner mutation |
| GET /notifications | P12 | scoped priority cursor list, redacted |
| POST /notifications/{id}/read | P12 | idempotent read acknowledgement, never authorization |
| GET /goals/{id}/events | P12 | optional SSE reconnect from cursor, polling fallback |

Internal endpoints/ports: model generate; runtime run/cancel/read status; executor execute(action_id)/reconcile(action_id); learner-initiated GET /internal/v1/learning/streams and /streams/{id}/events?after_seq=&limit= plus narrow POST /streams/{id}/ack (doc 13); no push ingestion endpoint; advice rank(sanitized context) -> candidate IDs/scores/model version or abstain. Internal-only authenticated identities and private network. No public execute endpoint. All calls enforce request size/deadline. Use schemas in contracts/ as illustrative starter contracts. Extend API spec/OpenAPI and tests in each phase; version incompatibilities explicitly.
## Example workflow data lineage
goal G -> plan revision 1 -> task T -> attempt A -> artifact SHA256 -> verification V -> action P (hash) -> approval X -> ledger receipt R -> authoritative final outcome -> scrubbed event E -> learner contribution -> snapshot S -> shadow advice. Traceability IDs do not convey authorization. Learner receives no raw repository identifiers/content; pseudonymization minimizes linkage, not a proof of anonymity. Original event derived from one authoritative VerifiedOutcome per logical work/selection, not per attempt. See doc 13.
## Schema evolution
Additive compatible fields only within supported version, reject unknown versions at boundary and quarantine rather than silently dropping. Expand/contract migrations; do not destructively drop prior state on rollout. Data backfill idempotent; version snapshots and hashes. Test empty install and previous accepted migration upgrade. Backup before risky migration; document rollback/restore and validate no loss.
