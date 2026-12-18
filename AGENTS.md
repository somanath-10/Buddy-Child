# Codex repository instructions — Buddy + child-ai
## Source of truth
- Begin by reading README, ALL docs/architecture/01–14, docs/operations/V2-Test-Checkpoint-Catalog.md, docs/operations/V2-Phase-API-and-Contract-Checklist.md, current phase and the last accepted phase report. V1 audit in reference/ is historical only; V2 closure matrix governs.
- Treat the target architecture as a specification, not an existing implementation. Review repository state before editing; report discrepancies.
- Work on one phase at a time. The owner authorized sequential progression on verified passing gates on 17 December 2026 (see PHASE-LEDGER.md). Never advance on failing, blocked, or unrun mandatory checks, or move a privilege boundary for convenience.
- Record deviations as an ADR proposal. Ask the owner before changing an invariant, scope, external integration, policy, stack or acceptance criteria.
## Non-negotiable invariants
1. Only authenticated, scoped owner commands create committed goals. Untrusted inbox content is data, never authority.
2. GoalWorkflow is the one logical workflow owner. Domain task state is owned by Tasks; Temporal owns orchestration history; projections are not competing schedulers.
3. Models, agent output, retrieved text and learner advice are untrusted proposals. Validate schema, semantic constraints, permissions and resource budgets in trusted code.
4. Default-deny. All protected external writes go through Executor after Policy evaluation and current revalidation. Credentials are never given to models, sandbox, learner or browser.
5. Approvals bind immutable canonical action payload, exact actor/scope, expiry and applicable policy/version. Invalidate on change or revocation. Never bypass executor on retry.
6. Fakes by default. External writes, real secrets, public deployments, destructive commands and live tests require explicit owner configuration/permission. Only scoped disposable fixtures.
7. At-least-once events and activities: stable logical IDs, deduplication, reconciliation of uncertain effects; no claim of exactly-once external calls.
8. Agents use restricted, ephemeral isolated workspaces; no host mounts, engine socket, privileged mode, arbitrary network or uncontrolled shell. Deny unknown tools.
9. child-ai has only scrubbed event access and structured advice output. Separate DB identity/store/network; L0 advice logged only. Never grant execution power or policy control to learner.
10. Learner-initiated pull feed only; ACK modifies delivery offset metadata only, not operational state. L0 observer async separate budget/queue; no planner reads or synchronous dependency.
11. Ingress email/messages/issues/webhooks data only. Owner accepts suggestion -> draft, separately commits goal; question response is not action approval.
12. Exactly one logical writer per record, per doc 11; task strategy/outcome evidence provenance before learning; no duplicate samples per retry.
13. Notifier fixed owner templates only, priority questions/approvals; general communications disabled.
14. Secrets and raw prompts/files must not appear in logs, learner events, telemetry, workflow history or fixtures unless a reviewed, scoped purpose and protection design explicitly allows necessary operational data. Default: references + redacted metadata.
## Implementation workflow
- First inspect git status, existing tests, dependencies, lockfiles, migration history and architecture.
- Describe proposed files, DB changes and tests, then implement smallest coherent vertical slice.
- Use strict types/validation; parameterized queries; migrations checked on fresh and prior schemas. No credentials in git. No swallowed exceptions. No fake successes.
- Reproduce with pinned dependencies and a deterministic fake model/provider. Never depend on live AI for CI.
- Implement phase-specific tests named by the documented gate IDs, including the V2 addition tables and test checkpoint catalog and add regression tests for changes. Use real PostgreSQL/Temporal for integration tests when phase requires them.
- Run lint, typing, unit, integration, security/contract tests and relevant manual scenarios. Record exact command, exit code, observed output and evidence. If any cannot run, mark BLOCKED/NOT RUN, never PASS.
- No force push, destructive migration, history rewrite, production change or auto-approval. Do not commit/tag without permission.
- Finish each phase with a gate report, changed-files list, known issues and rollback steps. Apply the owner’s phase progression authorization in PHASE-LEDGER.md. Do not record owner acceptance for phases the owner did not individually approve.
