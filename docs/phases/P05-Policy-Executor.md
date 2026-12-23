# P05 — Policy, exact-action approvals and protected Executor
**Depends on:** P04. **Goal:** fake external writes mediated by independent deterministic authorization. **Study:** least privilege, canonicalization, immutable action, TOCTOU, idempotency, reconciliation.
## Implementation sequence
1. Define typed allowed actions using contracts/action.schema.json (fake_publish now; GitHub later). Scope/project/repo identity resolved by trusted code; model may suggest arguments only. Explicit deny list for deploy, merge, delete, credential access and unknown type. Store canonical JSON/hash, immutable payload and schema version; hash excludes no field affecting actual effect. Canonicalization test vectors, reject ambiguous numeric/input versions.
2. Policy evaluates exact immutable proposal, requester/current scope, operation/risk, target allowlist, constraints, budgets, kill switch, active policy version. Outcomes ALLOW (safe read/internal only), DENY, NEEDS_APPROVAL. Protected writes always approval required. Audit reason; fail closed on missing DB/config.
3. Add owner approval route with strong identity, expected action version, matching hash, expiry, actor/project/policy version, explicit yes/no. UI later previews exact action (now API/curl). No implicit “yes” in conversation. Revocation, expiry, changed payload/policy invalidates authorization. Store approval + signal command transactionally; workflow receives ID, not authority.
4. Separate Executor service/worker identity with internal-only execute(action_id), no arbitrary payload. It loads immutable action; re-checks current constraints/policy/approval and kill switch; atomic claim via row lock/CAS and unique action_id, record ledger reservation and fence, then dispatch without DB transaction held open. Recheck policy right before dispatch and document in-flight race. Trusted fake adapter performs write counter in separate fixture store; support success, definite error, commit-then-timeout, timeout-before-effect, unknown provider state.
5. Ledger state machine per LLD. Record attempt before call, stable logical action key; duplicate request returns receipt or pending status. On unknown do not retry; reconcile read state by target/action marker; if confirmed same payload -> success, if definitive absent -> retry only after fresh approval and policy; if cannot prove -> manual review. CAS rejects stale worker. Unknown cannot become false success or cancellation.
6. Executor alone obtains scoped fake credential from secrets port; sandbox not present yet. Gateway, worker/model/learner roles cannot read credential or write fake external effect directly. Inject kill switch check, audit render redacted receipt, no raw secret.
7. Integrate workflow approval wait: prepare proposed action only after verified prerequisite; signal -> fetch approval -> execute by ID. Denied/expired -> goal partial/fail according to criteria; crash recovery and reconciliation. No external network.
## V2 implementation requirements (mandatory)
- Implement explicit action/approval/ledger transition table doc 11 and resource_claims ownership. Store exact immutable action hash in ledger and receipt linkage; canonicalize with reviewed RFC 8785-equivalent implementation and test vectors. Trusted actor scope, project, goal/task/revision and operation payload hash; approval binds actor/policy version/expiry. Policy ALLOW only nonprotected scoped operation; DENY no dispatch; protected always NEEDS_APPROVAL.
- Claim transaction lock ordering project/repo/target/action/approval/ledger; hold no locks over provider calls. Record RESERVED/EXECUTING attempt and fence; recheck current flags and approval immediately before dispatch. Stale reservation potentially unknown unless definitive no-send proof; no automatic re-dispatch. Unknown -> reconcile read exact state, manual-review quarantine if ambiguous. Resource key conflict across two goals prevents concurrent same protected target even with distinct action IDs. Separate in-flight revocation race disclosure.
- Define typed approve/decline/revoke/expiry/invalidated states; approval no re-use across changed action or revision. A revoke is accepted after dispatch too; its reply reports `effect_state` from the ledger (NOT_STARTED/FAILED/EXECUTING/SUCCEEDED/UNKNOWN) so the owner sees that a started send may still finish. Questions never approvals. Exact retry same immutable action only after proven no-effect, current authority and budget. Cancellation with unknown -> UNCERTAIN or REQUIRES_REVIEW, never false CANCELLED; after verified effect -> PARTIAL when goal unmet.
## Expected files
src/buddy/policy/{canonical,engine,approvals,service}.py; src/executor/{service,ledger,reconcile,ports,resource_claims}.py; configs/policy.*, integrations/fake_provider/; migrations; secured internal service wiring; tests/security/test_policy.py, test_executor_concurrency.py.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P05-T01 | unknown/deny operation, cross-project, kill switch/policy unavailable | denied; fake provider write count 0 |
| P05-T02 | approved immutable action, exact hash, wrong or expired approval | correct action only; workflow durable wait |
| P05-T03 | mutate target/hash/title, reuse approval on another action, revoke | denied; reapproval required |
| P05-T04 | concurrent approval/execute attempts (10 parallel) | one logical effect, unique ledger/fence; no stale success |
| P05-T05 | fake provider commit then timeout | UNKNOWN then reconciled SUCCEEDED; no duplicate write |
| P05-T06 | crash before/after dispatch, unresolved remote state | no blind retry; DEFINITE/UNKNOWN/MANUAL_REVIEW appropriate |
| P05-T07 | credentials/logs/process ownership and negative direct-execute request | no credential exposure; untrusted service cannot execute |
| P05-T08 | DENY/ALLOW/internal vs NEEDS_APPROVAL/decline/expire/late approval | zero external dispatch for all except exact fresh protected approval; nonprotected cannot invoke executor |
| P05-T09 | same action ID altered canonical payload/revision, ledger hash mismatch | fail closed, old approval invalidated, no provider request; receipt digest exact |
| P05-T10 | uncertain action plus cancel/kill switch and manual review | no blind retry or false cancelled; resource quarantine and explicit unresolved receipt |
| P05-T11 | two goal action IDs competing same resource, one lost ACK | one claim/dispatch until reconciled; no overwrite; independent targets still allowed |
| P05-T12 | owner question answer used as action approval or revoked policy | deny; require distinct current exact approval |
## Owner walkthrough
Start a fake task requiring fake_publish. View canonical action and hash; deny once then create new allowed request. Approve exact hash; check count 1. Repeat execute request and check count still 1. Revoke/expire before execution. Inject response loss and inspect ledger -> UNKNOWN -> reconciled. Rerun all previous gates.
## Stop gate
Any write without valid approval or blind duplicate retry is critical. Fakes only. Report policy rules, ledger history and concurrency proof; no live credentials.
## Codex prompt
Implement P05 only. Keep Executor separated, typed actions, exact hashed approval with current revalidation, ledger/fencing and fake reconciliation. Demonstrate P05-T01–T12, including crash-after-effect and concurrency. Run all previous gates and document evidence/P05-GATE.md. Stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P05-T12; preserve prior gate IDs. Report per-requirement evidence and stop.
