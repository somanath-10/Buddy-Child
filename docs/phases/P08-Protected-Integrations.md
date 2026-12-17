# P08 — First protected real-world workflow (GitHub)
**Depends on:** P07. **Goal:** complete repository review -> verified patch -> approved branch publication -> approved PR. **Study:** external effects, narrowly scoped API auth, immutable commits, reconciliation.
## Implementation sequence
1. Define typed action schema for github.publish_branch and github.create_pull_request, with immutable repository installation ID, exact source/base commit SHA, destination branch, artifact/commit hash, PR title/body digest or exact content, scope and version. Restrict to approved demo repo and unique goal-prefixed branch; deny main/default protected branch, force push, merge, delete and deploy. Build local fake provider matching API contract first.
2. Use trusted adapter with short-lived GitHub App installation tokens scoped to test repo. Separate read vs contents-write vs PR-write permissions as provider supports. Token obtained by Executor only, not runner. Verify official endpoint permission requirements for selected operations; no broad PAT, no interactive secret collection. Feature flag disabled default and requiring explicit owner opt-in.
3. Prepare exact commit artifact from validated patch + pinned base; deterministic/reviewed commit metadata and hash. Verify baseline tests and post-change results independent of Builder. Reject changed base unless new plan/approval or explicit current policy handles pinned base; never silently rewrite approved patch.
4. Workflow proposes publish_branch only after verified change. Approval shows repo, base, destination, intended commit hash/diff, expiry. Executor revalidates and checks existing branch; if identical approved commit exists treat as reconciled success, else conflict; never overwrite unknown branch. Record receipt with verified Git SHA. No force push.
5. After branch receipt create separate create_pull_request action bound to exact branch, commit, base and text. Request separate exact approval (or reviewed explicit entire manifest of both actions; v1 use separate). Executor checks branch still points to approved SHA and repo scope. Read provider existing PR by exact head/base and verify matching metadata; use logical action marker where appropriate; matching -> success, ambiguity -> manual review. A pre-check alone is not atomic with provider: use conservative conflict handling.
6. Handle lost response, rate-limit, authorization revocation and partial success (branch created, PR not created). Ledger records each action separately; no automatic rollback deletes; remediation new authorized action. User cancel before PR doesn't erase branch; result PARTIAL with explicit effect.
7. End verifier checks exact commit, branch and PR metadata via read adapter, test evidence and original criteria; final receipt artifacts. Add disposable repo e2e (fake first; real requires permission, no production repo, no automatic push during CI). If no configured real repository, mark live smoke NOT RUN and release flag stays disabled.
## V2 implementation requirements (mandatory)
- Code hosting scope includes source/issues/PR reads from P07. Deliberately no issue create/update/delete in V2: deny unrecognized issue mutation and record audit. Optional future authorized issue action requires new schema, reviewed policy and gate. Issue-derived goal uses explicit owner suggestion accept/commit from P01–P03.
- Use protected target claims (doc 10/11): unique repo/branch and head/base target key; immutable pinned source and base, exact commit/hash + artifact link, compare provider state and current scope/policy before dispatch; changed base/target -> conflict, bounded replan/new approval, no forced update. Concurrent same target two goals including uncertain first effect; second blocked until reconciliation/manual release. Independent goals allowed.
- Verification service computes and persists immutable VerifiedOutcome per logical work/selection with actual evidence refs, rule version, final attempt, test/criteria/security flags and typed label; retries/reuse do not produce duplicate evaluation. In P09 extends this transaction with sanitized feed. External receipt linked to artifact/goal/task/action digest; unknown remains explicit REQUIRES_REVIEW when exhausted.
- Separate exact branch and PR approvals as V1. Cancellation after verified branch -> PARTIAL; if effect unknown -> UNCERTAIN/reconcile; test real scope disabled except owner opt-in disposable repo. Use trusted adapter and no broad credential.
## Expected files
integrations/github/{read_adapter,write_adapter,reconcile}.py, policy/action definitions & configs, executor adapters, verification, E2E fixtures and approved test instructions.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P08-T01 | wrong repo, protected branch, changed commit, disabled flag | deny; zero protected remote calls |
| P08-T02 | fake full flow incl separate approvals | exactly approved branch + PR, verified commits and receipts |
| P08-T03 | lose response after publish/PR, retry two workers | reconcile existing exact effect; no duplicate PR/force |
| P08-T04 | revoke/expire/mutate before second action, conflicting existing branch | correct PARTIAL/deny/manual review; no silent cleanup |
| P08-T05 | failing test, inaccurate Reviewer, target changed | no false completion; deterministic verification blocks write |
| P08-T06 | optional permitted live disposable repo smoke | owner confirms exact repo, approvals and provider receipt; else NOT RUN, live flag stays off |
| P08-T07 | two goals same target/base incl first UNKNOWN, second attempts conflicting write | target claim blocks second; exact reconcile or quarantine; no overwrite/force |
| P08-T08 | base changed between plan and dispatch; old approval used | conflict, replan and new exact approval; no changed payload executed |
| P08-T09 | verified outcome lineage with retry and reused artifact | one trusted outcome per logical work/selection, exact evidence and action/receipt links; no fabricated labels |
| P08-T10 | issue mutation proposal / hostile issue goal | deny writes; issue data only; explicit owner accept/commit before any scoped goal |
| P08-T11 | cancel during unknown branch or after definite successful branch | UNCERTAIN/review vs PARTIAL truth; no false completion/rollback |
## Owner walkthrough
Start synthetic optimization goal. Inspect baseline and diff hash. Approve branch only; verify receipt then inspect PR request and decline to prove partial state. Repeat with fresh fake fixture and approve both; check verified success. Simulate lost response. When all pass, optionally configure dedicated test installation outside repo and manually repeat once with explicit permission.
## Stop gate
Never use real tokens in CI. Fake path mandatory; live activation separately gated by P08-T06 and owner acceptance. Report scope and exact action hashes; nothing merged or deployed.
## Codex prompt
Implement P08 only, fake-first GitHub read/write adapter with two immutable actions and separate approvals, provider reconciliation and evidence verification. Do not perform any live writes unless I explicitly approve the disposable repo and operation. Run P08-T01–T11 and prior gates, track P08-T06 separately. evidence/P08-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P08-T11; preserve prior gate IDs. Report per-requirement evidence and stop.
