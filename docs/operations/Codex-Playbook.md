# How to work with Codex phase by phase
## Initial setup
Extract the ZIP. Copy its contents into a new or existing project repository. If existing project, preserve existing code and history; have Codex inspect discrepancies before implementing. Use VS Code/Codex CLI from repository root. Read AGENTS.md. Install prerequisites after agreeing versions in P00. There is no runnable project in this ZIP yet.
## First prompt
```text
Read AGENTS.md, README.md, docs/architecture/01-HLD.md through
14-V2-Audit-Closure-and-Requirements.md,
docs/operations/V2-Test-Checkpoint-Catalog.md, docs/operations/Codex-Playbook.md,
and docs/phases/P00-Foundation.md. Check repository status.
Present implementation plan, affected files, dependencies, tests, and
security boundaries. Implement only P00. Actually run every acceptance
test and save evidence/P00-GATE.md using templates/PHASE-GATE.md.
Never mark an unrun test PASS. Do not commit/tag or proceed until I accept.
```
For subsequent phases, replace P00 with exact file/link; include previous accepted evidence and git diff. Use all original and V2 gate IDs; paste phase-specific prompt at end of its guide.
## Session 1: inspect and plan
Ask Codex to list actual current files, migrations, dependencies, test suite, prior phase statuses, invariants and gaps. Have it identify blockers and propose minimal changes. If scope mismatches, pause for decision.
## Session 2: implementation
Only current phase. Prefer unit tests and contracts before integration. Implement domain transitions then persistence/adapters, then API, then e2e. Do not install unnecessary dependencies. Ask why each new component is needed; pin what is used. Dependency changes, real network access and destructive operations require review.
## Session 3: verification (fresh context if possible)
```text
Review the CURRENT phase against its spec and AGENTS.md as an independent
reviewer. Inspect all changed files and any dependent paths. Re-run the
phase gate and all previously accepted regression checks. Look for incorrect
state transitions, unprotected writes, cross-scope data leaks, duplicate
effects, missing rollback/recovery, false positive test assertions, and
migrations that fail from the previous phase. Do not weaken tests to make
them pass. Produce findings with severity, file/line, reproduction and fix.
Mark all blocked/unrun tests explicitly. No next phase or live external effects.
```
## Session 4: owner verification
Use manual walkthrough in current phase. Read test assertions, not just summary. Verify expected counts/IDs/state from database/API rather than relying on model narrative. Re-run exact commands on own machine. If any gate fails, ask Codex to fix within current phase and rerun previous regression. Treat security/data integrity/crash recovery failures as blockers.
## Session 5: signoff
Complete gate template with dates, branch/commit SHA, exact commands/status, evidence filenames, observed outputs, open issues, rollback instructions. Update phase ledger only after owner personally accepts. Example git workflow (execute only after review):
```bash
git status
git diff --check
git diff
# Review exact staged paths; do not blindly stage secrets.
git add <reviewed-files>
git commit -m "feat: complete phase 00 foundation"
git tag phase-00-passed
```
Do not use git reset --hard or force push for rollback. Preserve backups and ledger. Use revert/new migrations as appropriate. Start next phase in new branch from accepted baseline.
## Common failure prompts
- "Reproduce this failure in a minimal deterministic test, explain cause with file/line evidence, then implement fix and rerun all relevant prior gates."
- "Show the state of goal/task/action/approval before, during, and after the injected failure. Do not infer success from logs alone."
- "Audit architecture boundaries using import and integration tests; attempt safe synthetic unauthorized calls and demonstrate denied effects."
- "List all assumptions, tests you could not run, mocks used versus real services, and unresolved risks. STOP before next phase."
## Learning while building
Before each phase, read the concepts and linked references. Ask Codex to explain each new module's inputs/outputs, state ownership, failure handling, alternatives and why not over-engineer. Then have it walk through one request using trace/evidence IDs. This is how you learn system design rather than merely generate source code.
