# How to work with Codex phase by phase
## Initial setup
Work from this checkout and preserve existing changes and history. Follow the [developer guide](../../START_HERE_V2.md) and [repository rules](../../AGENTS.md). Pick the current authorized phase from the [phase ledger](../../PHASE-LEDGER.md); don't reinitialize the completed foundation.
## Prompt for the current phase
```text
Read AGENTS.md, README.md, docs/architecture/01-HLD.md through
14-V2-Audit-Closure-and-Requirements.md,
docs/operations/V2-Test-Checkpoint-Catalog.md, docs/operations/Codex-Playbook.md,
and the current authorized phase document and its relevant gate evidence.
Check repository status. Identify the smallest change, affected files,
test plan and authority boundaries. Implement only the requested phase
work. Run the applicable mandatory gates and previous regression, and
record results using templates/PHASE-GATE.md.
Never mark an unrun test PASS. Do not commit or tag without permission.
A failed, blocked or unrun mandatory test stops phase progression.
```
Include the exact phase file, prior evidence and actual diff. IDs are defined by the current checkpoint catalog. P14 is not part of routine progression.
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
Complete gate template with dates, branch/commit SHA, exact commands/status, evidence filenames, observed outputs, open issues, rollback instructions. Distinguish PASS (local) from ACCEPTED in the phase ledger; only the owner grants ACCEPTED. Follow the recorded progression rules. Example git workflow (execute only with explicit approval):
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
