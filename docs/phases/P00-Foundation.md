# P00 — Foundation and architectural decisions
**Depends on:** none. **Goal:** reproducible local skeleton, no AI or real external actions. **Study:** modular monolith, dependency inversion, Git, environments, database migrations, CI.
## Before writing code
Read root AGENTS.md and architecture docs. Confirm Python supported stable version (propose 3.12), uv lock, FastAPI/Pydantic/SQLAlchemy/Alembic, PostgreSQL, pytest, ruff, mypy; Node LTS later. Resolve compatible versions from official docs; pin exact versions and container tags/digests after testing. Record ADR acceptance and actual developer OS/resources. Do not put real credentials in environment examples. If existing repo, inventory rather than overwrite.
## Implement in order
1. Initialize repo and branch only if owner requested; copy handbook and decide accepted ADRs. Create package directories src/buddy/gateway and src/common first; don't scaffold empty services pretending they work.
2. Configure pyproject, lockfile, lint/format/type checking, pytest with markers unit/integration/contract/e2e/security/chaos/load; add architecture import tests.
3. Build settings object: explicit env=dev/test/pilot, fake adapters enabled by default, protected writes disabled, learner disabled, separate secrets via env/secret files outside source. Reject insecure pilot config. .env.example placeholders only; ignore .env, tokens, data, caches, raw evidence.
4. Add FastAPI app factory, structured errors, request/correlation IDs, health/live and ready endpoints. Readiness checks DB via bounded query; no secrets/host paths in output. No public business endpoints.
5. Docker Compose for PostgreSQL and API local-only, healthchecks/persistent named volume. Alembic base migration and ownership convention. Local dev use disposable DB, distinct test DB. Ensure no DB port publicly exposed.
6. Add Makefile targets `bootstrap`, `dev-up`, `dev-down`, `migrate`, `lint`, `typecheck`, `test-unit`, `test-integration`, `test-contract`, `test-regression`, `check`, and `test-phase PHASE=P00`. Document exact alternatives and dependencies. CI uses reproducible sync, migration upgrade, smoke test, secret scan, no live keys.
7. Add gate report, phase ledger and evidence directory, safe sanitized output. Record software versions, resource defaults and rollback (stop containers, revert code; keep data unless disposable cleanup explicitly requested).
## V2 implementation requirements (mandatory)
- Freeze ADR A01–A23 after owner review. Read original diagram and canonical requirement IDs in V2 closure matrix. Record chosen implementation versions and any explicit deviation.
- Establish one authoritative writer per family (doc 11), interfaces/architecture import tests, migration ownership metadata and role grants. Create direct query/command, bounded volatile ProgressHint bus and durable command/outbox ports; no business state from volatile events.
- Set reproducible test harness with `make test-phase PHASE=P00` and `make test-gate GATE=P00-T01` (implement lookup/pytest marker mapping, fail if missing/zero collected). Implement gate manifest schema and evidence reports; assert every mandatory gate collected and run. Tests can be split by integration environment; missing dependency -> blocked, not success.
- Add CI check of package contracts and reference semantic checks; enforce no dependencies from learner/runtime to protected adapters, no DB credentials for sandbox. Environment flags (fake mode, approve live writes off, learner L0 off until P10, disabled Researcher/Comms/optional integrations). Initial role matrix and local security tests.
## Expected change set
pyproject.toml, uv.lock, Makefile, .env.example, .gitignore, src/buddy/gateway/{app,errors,settings}.py, src/common/, migrations/buddy/, infrastructure/compose/, tests/, .github/workflows/ci.yml. Update README quickstart, ADRs.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P00-T01 | Fresh checkout bootstrap, migration, health | repeatable commands, live/ready 200; no private data |
| P00-T02 | lint/types/unit/CI full clean | actual exits; no skipped mandatory checks |
| P00-T03 | Forbidden dependency imports and configuration tests | runner/learner cannot import write adapter; pilot insecure defaults fail |
| P00-T04 | DB stopped | live 200, ready 503; restart restores ready |
| P00-T05 | Migration from empty DB and rerun | correct version, no duplicate schema changes |
| P00-T06 | Scan repo, logs and CI config | no real keys/secrets and no live call |
| P00-T07 | one-owner writer matrix + module import/role checks | no alternate owner paths; independent role denies unauthorized DB access; document same-process boundary |
| P00-T08 | direct vs volatile vs durable port contract | drop volatile hint; no business state changes; durable command persisted and visible |
| P00-T09 | gate runner unknown/empty selection, evidence status | fail nonzero on nonexistent/zero collected gate; required NOT RUN blocks owner gate; prior phase regression can run |
## Owner walkthrough
Use documented bootstrap command; run dev-up, migrate and curl health endpoints. Stop DB, observe readiness fail, restart and rerun. Run make check. Inspect git diff and lockfile. Code only phase 00; no model calls, goals or execution.
## Stop gate / failure handling
If lockfile, migration or health fails, stop and fix before P01. Deliver exact logs, environment limitations, accepted ADRs, commands and git diff. Gate requires actual execution; don't mark skipped CI as green.
## Codex prompt
Implement P00 only from this file and root AGENTS.md. Inspect workspace first. Build a minimal reproducible local skeleton with version-pinned dependencies, no external integrations. Run P00-T01–T09 and document evidence and known blocks in evidence/P00-GATE.md, update phase ledger, show changed files and rollback instructions. Stop without commit/tag or next-phase implementation until I approve.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P00-T09; preserve prior gate IDs. Report per-requirement evidence and stop.
