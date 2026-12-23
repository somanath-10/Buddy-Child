# V2 — API, contract and test implementation checklist
Each phase should create/update the actual OpenAPI document, schema models, code ports and API contract tests before endpoint implementation. This table defines endpoint scope and behavior; response state and ownership are further specified in docs 05, 10–13. Use /api/v1 for public owner APIs and /internal/v1 for service APIs only. All resource IDs checked for scope, mutation requires actor and audit, use Idempotency-Key where stated. Return typed error {code,message,request_id,retryable}; 401 missing identity, 403/404 foreign scope, 409 stale/hash conflict, 410 expired where appropriate, 413/422 invalid/oversized, 429 limits, 503 dependency unavailable. Request/response examples in contracts/ are domain contracts, not blind public request acceptance. For every mutation assert before/after rows and absence of unauthorized side effects.

| Phase | API/port | Accepted input and result | Authority / test evidence |
|---|---|---|---|
| P00 | GET /health/live /health/ready | bounded health result | no sensitive config; DB unavailable ready=503 |
| P01 | GET /me /projects /inbox | authenticated membership and scoped cursor list | IDOR negative, no other project |
| P01 | POST /webhooks/{provider} | raw verified provider envelope -> 202 inbox id | trusted verification, no client actor authority, duplicate same digest |
| P01 | EmailIngress/MessagingIngress internal | trusted provider/poll event -> inbound-envelope | mapped account/channel, reject spoof/replay; no tools |
| P01/P02 | POST /inbox/{id}/review, GET /inbox/{id}/suggestions | review/summarize/dismiss, bounded untrusted suggestion | owner scoped, no goal |
| P02 | POST /suggestions/{id}/decision | decision, expected_version/key -> draft ID on accept | one draft per suggestion, dismiss terminal, no implicit goal |
| P02 | POST /conversations/{id}/messages, POST /intent-drafts, GET /intent-drafts/{id} | scoped text/transcript/draft | no arbitrary tool, clarify ambiguity, owner edits |
| P02 | internal ModelGateway.generate | trusted model-request -> validated result, model-usage | purpose+agent+data policy and budget; no raw creds |
| P03 | POST /goals | draft_id/version/key -> 202 goal_id | explicit owner commit, same key idem; P04 one start |
| P03 | GET /goals/{id}, /goals/{id}/tasks | scoped state/version/criteria | domain owner read only |
| P03 | PlanValidator/Registry selector | plan proposal -> trusted pinned strategy-selection | validated graph/criteria/version; no authority from model |
| P04 | POST /goals/{id}/cancel | expected_version -> accepted cancel request | durable signal, no instant rollback |
| P04 | GET /goals/{id}/workflow | safe projection/version | not scheduling source |
| P04 | GET /goals/{id}/questions, /questions/{id} | exact current question version/digest | only scoped owner |
| P04 | POST /questions/{id}/answer | owner-answer key/version/digest/choice/answer/decline -> 202 | one durable accepted answer; no approval |
| P04 | WorkflowBridge.start/signal | committed command ID -> durable delivery result | only worker identities, stable ID, replay |
| P05 | GET /actions/{id} | exact action payload/hash/decision/expiry | scope and artifact preview |
| P05 | POST /actions/{id}/approval, /actions/{id}/revoke | exact hash/version/decision + actor, revocation; revoke reply adds effect_state | no voice/email approval; current policy/expiry |
| P05 | GET, POST /actions/{id}/release (proposed, ADR A33) | exact hash/attempt/confirmation + actor | frees a stuck target only; never an approval, a send or a claimed outcome |
| P05 | internal Executor.execute/reconcile(action_id) | immutable action ID -> ledger/receipt | internal trusted identity only; no generic payload, current exact approval |
| P06 | Runtime.run/cancel/status and Tasks.report/heartbeat | run-spec, run-result, attempt/fence | runner never raw task DB; tool scope and cleanup |
| P06/P07 | Catalog.read | catalog-request -> catalog-result | approved exact digest, operation read only, no install |
| P07 | GET/POST /projects/{id}/facts | versioned scoped approved facts | explicit precedence, no automatic trusted memory |
| P07 | GET /projects/{id}/issues | scoped configured code repo, paginated issues | untrusted issue, accept suggestion separately; no issue writes |
| P07 | GET /artifacts/{id}, ArtifactService.register/link | scoped metadata/download, artifact/link records | ACL, digest, encrypted key ref, hold |
| P08 | GitRead/GitWrite adapters | pinned source/issues/PR reads; approved branch/PR writes only | exact target/resource claims; no force/merge/delete/issue mutation |
| P08 | GET /goals/{id}/verification | verified-outcome/receipt/evidence refs | verifier authority, no agent declaration |
| P09 | GET /internal/v1/learning/streams | authorized opaque streams | learner service identity only |
| P09 | GET /internal/v1/learning/streams/{id}/events | after_seq, limit -> feed-page or checkpoint-required | bounds, committed ordered sanitized data, no push |
| P09 | POST /internal/v1/learning/streams/{id}/ack | feed-ack -> delivery offset receipt | no operational mutation, monotonic and exact |
| P09 | Verification correction port | reviewed typed correction/tombstone | monotonic revision, atomic event, audit |
| P10 | internal Advice.rank | advice-request -> advice | read only, semantic validation, late diagnostic |
| P10 | GET /goals/{id}/learning-summary | shadow observation projection after execution | Buddy owns log, planner no access |
| P12 | GET /notifications, POST /notifications/{id}/read | scoped notifications/read ack | never approval |
| P12 | GET /goals/{id}/events (optional SSE) | volatile hint/version, reconnect snapshot | no critical state only in event bus |
| P12 | Speech/Push/Messaging fixed owner adapters | opt-in audio/transcription+read-back, typed notification | fake default, no arbitrary communications, exact owner auth |

## Schema and identity checklist for every port
- Strict object shape/size/enum and unknown version rejection; map to owned domain record, derive actor/service identity from trusted transport.
- Semantic contracts: cross-field consistency, actual resource scope, references existing/current version, allowed operation, deterministic validation; database unique/FK/CAS and role grants.
- Do not expose internal routes through public proxy. Test unauthenticated, wrong service role, wrong project, malformed and stale/replay. Use actual authoritative effect count; no status-code-only test.
- Approval/owner answer/pull ACK/notifications are distinct and cannot be swapped; reject shape and semantics. Provider credentials private, no leak to model/sandbox/learner.
- Document optional live adapter configuration and disposable opt-in before activation; no live CI keys or live claims. Implement fake fixtures and actual service integration where specified.
