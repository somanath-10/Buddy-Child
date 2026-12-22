# Test and quality strategy
## Layers
| Type | Approach |
|---|---|
| Unit | Pure DAG, states, canonicalization, policy, math, scrubber, idempotent rules |
| Contract | Validate JSON example, reject extra fields/unknown version, OpenAPI compatibility, provider fixture responses |
| Integration | Real PostgreSQL migrations/transactions/concurrent claims; real Temporal service/replay; actual object store ACL and sandbox controls where introduced |
| E2E | Synthetic owner commands to verified task/approved fake action/receipt/experience/advice; web/mobile flows |
| Security | Negative authorization, isolation, secret leakage, replay, network tests, hostile untrusted text fixture; controlled test host only |
| Chaos | Deterministically inject crashes and timeouts at before/after transaction, start, dispatch, ACK, cursor, approval; verify state and effects |
| Evaluation | Frozen test cases for structured output, plan validity, decision quality, regression tests; offline learner metrics |
| Load | Reproducible fixture model, queue latency, throughput, saturation, backpressure; record hardware |
## Standard commands
```sh
make bootstrap
make lint typecheck check-package
make test-gate GATE=P00-T01
make test-phase PHASE=P00
make test-regression THROUGH=P00
make check THROUGH=P00
```

Replace P00 with the intended phase after preparing its fixtures. Use the registered
gate IDs for chaos, browser/native, load, and restore checks; do not assume there are
separate Make targets for those suites. The Makefile also exposes marker suites with
`test-unit`, `test-integration`, `test-contract`, and `test-security`. Portable CI uses
`make ci-portable` through P11, not a full release.
`traceability/gate-tests.json` pins the exact tests each checkpoint must run; a gate whose
pinned test is missing, or that has no pinned tests, is BLOCKED rather than PASS. After
adding, renaming or removing a gate-marked test, run `make pin-gate-tests` and review the diff. Bare `make check` selects the P13
regression by default. The [release workflow](P13-Local-Release.md) additionally binds
the exact prepared images to an independent scan and same-run records.

Avoid tests dependent on wall-clock sleep; use fake clocks or time-skipping timers where valid.
## V2 required checkpoint catalog
Read the [checkpoint catalog](V2-Test-Checkpoint-Catalog.md): 159 test IDs, preconditions, E01–E12 end-to-end walkthroughs and gate command contract. Use traceability/gates.json for exact gate selection; test-gate must fail on missing/zero tests. Source requirements and audit fixes linked in traceability/requirements.json. Do not confuse reference semantic fixtures with application tests.
## Universal gate
- All mandatory acceptance tests actually run and pass. Optional live tests clearly marked NOT RUN; capability stays disabled.
- Lint, type checks, unit/integration/contract tests, migration fresh + prior baseline upgrade, security negative tests and all previous phase tests pass.
- No actual production effects, hidden disabling, fake success, test skips masquerading as pass, or secrets in evidence.
- Tests assert observable effects (DB row, fake provider counter, hash, state, network denial) not only status code. Keep raw logs outside repo or redact.
- For concurrency use synchronized barriers and repeated runs; assert uniqueness and stale fences, not timing luck. For crash tests kill actual worker/DB service in disposable environment at deterministic hooks, not just raise mocked exception.
- For LLM eval use deterministic fixtures in CI and optional explicitly authorized non-sensitive live benchmark. Report variance and model version. Model output validation and security via trusted code.
## Golden synthetic demo
Fixture repo: small API/query mock and a known slow path; baseline tests and stable benchmark; safe patch fixture. Goal wants measurable improvement, no deploy. Builder -> Reviewer -> verified patch -> optional fake branch and PR approvals -> receipts -> eligible experience -> shadow advice. Include failing tests, wrong target, unauthorized sender, expired approval, duplicate effect, learner unavailable, cancellation after first effect. This serves as regression across phases.
## Suggested coverage
Use coverage to identify missing critical branches, not as guarantee; initial target >=80% domain branch coverage and 100% explicit critical decision paths exercised, measured once code exists. No skipped mandatory gate. Security and state correctness outrank aggregate percentage.
