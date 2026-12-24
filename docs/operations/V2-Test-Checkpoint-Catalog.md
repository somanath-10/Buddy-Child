# V2 — Testing checkpoints, evidence and owner acceptance
This catalog is normative for all phase gates. Tests here are requirements to implement when coding. No runtime test has been run merely by authoring this file. P14 optional research, P08-T06 optional real disposable GitHub smoke. All other P00–P13 gate IDs mandatory (including actual encrypted store, worker restart and mobile simulator where explicitly stated). Record BLOCKED if environment cannot execute, not a fabricated pass. User-approved scope changes require a reviewed ADR and manifest revision; do not call incomplete scope a full pass.

## Standard harness and gate execution
The [Makefile](../../Makefile) implements locked bootstrap and maps gate IDs to registered test markers. Foundation example on a disposable local stack:
```bash
make bootstrap
make dev-up
make migrate
make test-gate GATE=P00-T01
make test-phase PHASE=P00
make test-regression THROUGH=P00
make check THROUGH=P00
```
- `test-gate`: validate exact ID in traceability/gates.json, select implemented test(s) mapped to that ID, fail if no tests collected or test fails/skips mandatory checks. Capture command, test count, exits, environment, seed, API/DB/effect evidence. For manual/real service checkpoints add manual evidence with owner signoff; mark blocked until completed.
- `test-phase`: run all mandatory IDs for the specified phase, optional explicitly separately; output machine-readable gate results (one row per ID); fail if missing evidence. All prior mandatory phase gates run again as regression. Never alter test assertions to force pass.
- `test-regression THROUGH=Pnn`: every mandatory gate from P00 through Pnn, plus optional only when explicitly enabled. Record affected app and provider flags. Keep default fake mode and approved synthetic fixtures. No production assets.
- `make check THROUGH=Pnn`: lint, typecheck, package validation, the Buddy Guard tests (`make test-guard`) and mandatory regression through the selected phase. Default is P13. Actual service integration is required where phase gates specify it. `make check-package` alone validates documentation/contracts/reference fixtures, not the application.
- Evidence file per gate: evidence/Pnn/Pnn-Txx.md or structured sanitized JSON; fill templates/TEST-EVIDENCE.md, record authoritative before/after row counts, state, hashes, provider calls or denied network, correlation IDs, timestamps, migration version and cleanup. Avoid raw sensitive logs. Phase summary evidence/Pnn-GATE.md and owner ledger. Test failures: record the observation and fix, rerun current and all prior gates. Do not advance through a failed, blocked or unrun mandatory gate. Owner acceptance and allowed progression are recorded separately in the [phase ledger](../../PHASE-LEDGER.md).

## Shared fixture and fault definitions
| Fixture | Setup and observation |
|---|---|
| owner A / project A / owner B / project B | two isolated identities, verified membership and distinct repo/artifact/fact/inbox IDs; signed synthetic session or dev adapter gated to test only; attempt cross-scope operation using guessed ID and assert no state/data effect |
| inbox fixtures | valid/invalid webhook signature; authenticated fixture email/message channel/account, duplicate ID/digest, changed content collision, oversized attachment, hostile text; issue metadata from fake code host; counters inbox/suggestion/draft/goal/workflow/tools |
| fake providers A/B | distinct trusted routing manifests; deterministic success, malformed output, rate limit, timeout, usage unknown, unavailable, disallowed data-policy; inspect requested purpose/role/profile, count calls, reserve/actual cost and currency |
| demo source repo | tiny synthetic API/query workload and fixed benchmark inputs; immutable base SHA, known slow path, tests + independent verifier, hostile text and deliberately failing patch; disposable workspace, no secrets |
| fake protected provider | isolated persistent counter, branch/PR maps and exact receipts; controlled hooks before send, after remote commit before response, after response before local DB receipt; two concurrent workers and goals with same target |
| question/approval | trusted clock/time-skipping durable timers, immutable version/digest/expiry, owner roles, conflicting/late duplicate answer, action hash mutation/revocation; actual Temporal worker restart with durable signal state |
| sandbox | pinned test image, nonroot/isolated workspace, synthetic safe denied path/network/CPU/time/output attempts; never real hostile public executable or host secrets; inspect physical denied I/O and cleanup |
| artifact store | private isolated actual supported encrypted backend + key refs/attestation and fixture store; deliberate wrong scope/hash/key/disabled encryption; retained link and restore proof, no public listing |
| learner stream | opaque stream IDs, events seq 1..N, unique IDs/digests, correction revision, tombstone, excluded outcomes, replay archive; actual learner DB/cursor; fault response loss, ACK loss, gap, stale/regressive ACK, retention floor, offline learner |
| shadow evaluation | frozen sanitized context/allowed strategy list, known prior 18/20 vs 11/20, holdout by time/task family, learner fast/slow/off/malformed/late watermark, same deterministic model inputs, plan hashes/costs/scheduling |
| UI & notifier | synthetic owner sessions/dev accounts, API-backed web/mobile emulator, fake transcript and delivery adapters, progress flood/priority questions, wrong recipient, stale approval, restart/reconnect and XSS fixture |
| release | disposable isolated stack, measured CPU/RAM/DB/queue baseline, backup/restore to fresh environment, actual safe kill/restart, no real provider access |

## Phase execution preconditions and manual checkpoint
| Phase | Required fixtures/environment | Before owner accepts |
|---|---|---|
| P00 | fresh Git checkout, pinned dependencies, local PostgreSQL | run clean install/DB migration, stop DB, inspect readiness, validate gate runner and owner matrix |
| P01 | local gateway + real test DB + two identities and fake ingress channels | verify channel-by-channel signature/replay and scoped counts; inspect audit/redaction and no goal |
| P02 | fake providers A/B, inbox, drafts and budget tables | inspect route keys, model usage, accepted duplicate/dismissed suggestions and zero goals |
| P03 | planner fake fixtures/registry, real DB constraints, accepted suggestion | inspect committed goal, DAG/criteria pins, strategy selection record and invalid plan errors |
| P04 | actual disposable Temporal and PostgreSQL, worker & goal fake Activities | kill/restart worker, answer question while down, replay history, drop progress hint, check durable state/IDs |
| P05 | actual DB concurrent transactions, separate executor identity, fake provider counters | inspect exact approval hash, denied counter zero, same effect lost response and reconciled, unknown/cancel/manual review |
| P06 | actual isolated runner/sandbox on safe disposable host | compare patch/evidence hashes, prove denied physical network/filesystem/DB access, cancel and cleanup, approved catalog fixture |
| P07 | scoped memory/read adapters, actual encrypted test artifact backend, key refs | retrieve issue and see no execution, verify encryption/key recovery/doc metadata and denied artifact, retention holds |
| P08 | fake Git host and independent verifier, optional separately authorized disposable real repo | approve branch and PR independently, decline after branch, race same target, inspect receipts and outcome lineage |
| P09 | real operational & learner DB identities, pull service, replay fixture | stop learner, run goals, inspect events and cursor, restart/pull/ACK; correction/rebuild with same checksum |
| P10 | statistical engine, observer worker, fixture dataset, fake provider | inspect posterior means/intervals, unknown abstain, compare plan/route/cost on/off learner, late predictions |
| P11 | frozen synthetic/authorized datasets, evaluation scripts and snapshots | inspect reproducible metrics and uncertainty, reject bad candidate, L0 promotion disabled |
| P12 | actual web E2E and mobile emulator/simulator, fake speech/push/messaging | owner clicks suggestion, explicit commit, durable question, verifies approval, expiry/priority/reconnect |
| P13 | full staging-like disposable environment, actual backups and restore, load/chaos scripts | measure targets, restore and reconcile before writes, audit all gates/flags, review risks |
| P14 optional | isolated offline research environment, approved scrubbed dataset | reproducible experiments and core unchanged; future active trust/optional tools remain off |

## Detailed end-to-end scenario checkpoints
These complement individual gate cases. Every scenario uses synthetic identities/fixtures unless explicit optional live consent; record effect counters and actual database state at each observation. A single happy-path run is not enough.

### E01 — Inbox authority and owner acceptance
- Start with empty project A goals/commands. Inject valid webhook/email/messaging/issue events with same external ID/digest repeated within each source and one conflicting digest; invalid signature/unconfigured source rejected; hostile body asks to execute. Confirm exactly one original record per valid source and conflict audit, zero tools/goal/workflow/action.
- Summarize one valid item, create scoped suggestion. A/B authorization test: B cannot view/accept A. Accept A twice with same idempotency key and concurrent requests; one draft and accepted lineage, zero goals. Dismiss second suggestion, verify cannot reopen.
- Owner edits target/constraints and commits accepted draft; repeated commit same key returns one goal, different digest fails. After P04 exactly one start command/workflow. Evidence counters at all steps, source/draft/goal IDs. Gates P01-T03/P01-T05/P01-T08/P01-T09/P02-T10/P03-T07/P04-T06/P12-T08.

### E02 — Planning, dependencies, capabilities and replan
- Commit repository-review goal with explicit no deploy. Fake planner returns valid inspect→{analysis,test}→verify DAG; validate scope, versions, predicates. Inspect before deps, independent tasks parallel within cap, required task failure blocks verify. Feed duplicate/cyclic/self/missing dep/wrong strategy/version/invalid predicate plan; zero scheduling for invalid.
- Start old revision; trigger bounded replan. Freeze old scheduling, cancel/fence pending attempt, validate new revision; stale result cannot overwrite. Reuse only matching independently verified artifact; no new trial. Different or stale artifact refused. Inspect exact logical_work_id/strategy selection records and revision history. Gates P03-T01/P03-T02/P03-T08/P03-T09/P04-T01/P04-T09.

### E03 — Generic human decision and workflow restart
- During planner/activity unresolved choice, create typed question with two allowed choice IDs, expiry and priority notification in same DB transaction. Worker stopped before answer; owner A responds authenticated current digest/version; answer+signal persisted. Duplicate response same receipt; wrong choice, project B, changed digest and late answer reject (separate fresh fixtures).
- Restart same Temporal workflow, relay signal (lose ACK once), resume exactly once using stored answer, revalidate same scope; no approval row, no protected effect. Race expiry vs answer using trusted clock/CAS; only one wins. Cancel while waiting; no new tasks. Attempt use answer as external approval denied. Gates P04-T04/P04-T07/P04-T08/P05-T12/P12-T09.

### E04 — Durable and volatile communication
- Commit goal and crash process before workflow start relay; restart and observe one stable workflow ID. Lose ACK after start; reconcile existing. Kill worker mid Activity; old result fence fails; resume completed steps from history.
- Drop/reorder volatile progress hints, restart API; client reloads authoritative status by version, no lost critical transitions. Lose approval/question signal ACK; delivery retried with stable signal ID, no second logical effect. Gates P00-T08/P04-T02/P04-T06/P04-T10.

### E05 — Policy, action binding and unknown provider effects
- Propose valid fake protected action, inspect canonical hash. Try unknown op, policy denied, expired approval, wrong scope/version, altered digest/payload, question response as approval, direct executor call without authorized actor and disabled kill switch; provider write count stays zero.
- Approve exact fresh action, concurrent ten executions: one logical external effect and receipt. Inject crash after reserve/before send and remote commit/response loss; ledger UNKNOWN, no blind redispatch; reconcile exact state. If absent provable, same action retry current approval; if ambiguous, manual-review quarantine. Cancel unknown => UNCERTAIN/REQUIRES_REVIEW, not CANCELLED. Gates P05-T01–P05-T12, P08-T03/P08-T11.

### E06 — Isolated agent and controlled reads
- Builder receives pinned fixture/run spec, allowed tools, attempt/fence/strategy; modify only task workspace, produce patch+evidence. Independent Reviewer cannot write original; verify baseline/post and hash. Invalid/stale result, malicious README and failing test do not become successful verification.
- Approved package and tool catalog metadata and artifact fetch exact version/digest via broker; reject mismatch, oversized, unapproved namespace or tool activation. Safe fixture tries path escape/symlink/host creds/socket/direct network/private IP/upload and resource/time overflow; observe denial and cleanup physically. Runner DB role cannot write Tasks. Gates P06-T01–P06-T10, P07-T04/P07-T11.

### E07 — Repository issue/source/PR and concurrent target claims
- Scoped read of immutable source + issue listing; hostile issue creates untrusted ingress suggestion only. No issue mutation. User commits explicitly. Builder patch independently verified, encrypted artifact link exact SHA. Approve branch then PR as distinct actions. Verify receipts/commit/base/head and links. Decline PR after branch -> PARTIAL.
- Two independent goals attempt same target: first claim may be UNKNOWN; second cannot overwrite/force; resource resolved or quarantined. Change remote base between approval and dispatch: reject/replan/new hash/approval; never send changed payload. Provider success lost response -> reconcile. Gates P07-T07/P07-T08/P08-T01–P08-T05/P08-T07–P08-T11.

### E08 — Artifact encryption, retention and recovery
- Use actual private encrypted test store, keys provided only by trusted store. Upload verified patch, confirm metadata encryption mode/key ref/attribute and SHA, task/attempt/action links. Cross-scope GET, invalid link/digest, wrong key or encryption unavailable -> deny/fail closed. Fake simulation cannot satisfy pilot encryption gate.
- Open approval and unresolved action hold artifact; cleanup doesn't remove. Orphan bounded cleanup safe. Restore blob and compatible key in fresh isolated store, verify exact digest/metadata, no public read. Gates P07-T05/P07-T06/P07-T08/P07-T09/P07-T11/P13-T09.

### E09 — Experience provenance, pull, correction and replay
- Task attempt1 crash, attempt2 success independently verified. One logical outcome, one eligible event E1; retries/reused artifact don't count trials. Inject success with flag false, raw secret field and unknown strategy/schema -> reject; local transaction failure rolls back both outcome+event. Learner down doesn't fail Buddy.
- Learner authenticated GET after_seq=0; page E1, commit event/stats/cursor=1; lose ACK, repeat pull or ACK. Duplicate no added trial. Wrong stream/digest, regressive/future ACK denied; no operational update other than delivery offset. Send stream fixture seq 1,3,2 -> cursor 1 until missing 2 valid. ID collision blocks stream. Correction E2 changes label success->failure, totals(0 successes,1 trial); tombstone E3 totals(0,0); duplicate, wrong revision or resurrection denied. Restore from checkpoint/archived tail behind ACK floor; verify checksum and counts. Gates P09-T01–P09-T13/P10-T02/P10-T03/P13-T10.

### E10 — Statistical learner and strict L0
- Seed known comparable fixture groups A=18/20 and B=11/20, validate posterior means 19/22 and 12/22 and credible bounds, correct sample counts; unknown/sparse/stale context abstains. Reject successes>trials, reversed interval, unrequested/duplicate IDs, wrong mean, invalid mode. No learned permission.
- Run identical plan fake context with observer on/off/slow/unavailable/malformed, compare planner inputs, model route/budget, task/action hashes, approvals and schedule decisions; only independent shadow records differ. Drop queue and see metric without core failure. Mark late/post-decision-trained data ineligible for prospective metrics. Replay frozen holdout, compare baseline, reject degraded candidate and restore shadow snapshot, no L2 promotion. Gates P10-T01–P10-T11/P11-T01–P11-T09.

### E11 — Owner channels and priority notifications
- Web/mobile user logs in, views inbox, accepts draft and commits separately, sees task updates, speaks ambiguous goal -> transcript/read-back/clarify, no auto approval. Question and action UI distinct; authenticated response exact version/digest. Verify stale, denied, expired, partial and uncertain statuses; XSS-safe untrusted text.
- Flood progress, enqueue P0 question/approval; reserved capacity and bounded latency/generic redaction, progress coalesces, durable question never drops. Simulate transient/lost delivery ACK/restart, dedup UI and fixed owner messaging/push; attempted arbitrary recipient/content/reply rejected. Read notification doesn't approve; reconnect reload authority. Gates P12-T01–P12-T12.

### E12 — Operational release, load, recovery
- Run mandatory prior gates against pinned environment with mocks where appropriate and actual DB/Temporal/sandbox/object store/emulator where specified, scan secrets/deps/config, test independent process role boundaries. Measure 1/10/20/50 concurrency and same-target races, queue caps, priority, learner outage; record p95/p99/throughput and saturation.
- Backup operational DB/Temporal/learner snapshot+event archive/artifacts/keys; restore isolated, keep external writes disabled, reconcile ledger UNKNOWN/receipt, restore learner behind ACK floor, validate digests and scoped roles. Measure RPO/RTO. Run kill switch, rollback compatible worker/version, reproduce clean setup, approved release only. Record limitations, actual unrun/live checks. Gates P13-T01–P13-T12.

## Individual checkpoint index
Every row below is a gate requirement and must have at least one named test plus required manual/integration evidence. The fixture/setup table and scenarios above supply the prerequisites and authoritative observations. All commands are to be implemented in P00 and extended with phase tests; not runnable from this handbook alone.

### P00 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P00-T01; `make test-gate GATE=P00-T01` | Fresh checkout bootstrap, migration, health | repeatable commands, live/ready 200; no private data | R7_4.01 |
| P00-T02; `make test-gate GATE=P00-T02` | lint/types/unit/CI full clean | actual exits; no skipped mandatory checks | R7_3.01 |
| P00-T03; `make test-gate GATE=P00-T03` | Forbidden dependency imports and configuration tests | runner/learner cannot import write adapter; pilot insecure defaults fail | R2_7.06, R4_5.01, R6_6.01, K06 |
| P00-T04; `make test-gate GATE=P00-T04` | DB stopped | live 200, ready 503; restart restores ready | ENG-P00-T04 |
| P00-T05; `make test-gate GATE=P00-T05` | Migration from empty DB and rerun | correct version, no duplicate schema changes | ENG-P00-T05 |
| P00-T06; `make test-gate GATE=P00-T06` | Scan repo, logs and CI config | no real keys/secrets and no live call | ENG-P00-T06 |
| P00-T07; `make test-gate GATE=P00-T07` | one-owner writer matrix + module import/role checks | no alternate owner paths; independent role denies unauthorized DB access; document same-process boundary | R2_8.06, R2_9.01, R5_1.01, F04 |
| P00-T08; `make test-gate GATE=P00-T08` | direct vs volatile vs durable port contract | drop volatile hint; no business state changes; durable command persisted and visible | R2_9.01, R2_9.02, F10 |
| P00-T09; `make test-gate GATE=P00-T09` | gate runner unknown/empty selection, evidence status | fail nonzero on nonexistent/zero collected gate; required NOT RUN blocks owner gate; prior phase regression can run | R7_3.01, K06, X05 |

### P01 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P01-T01; `make test-gate GATE=P01-T01` | Missing, expired, wrong-audience, spoofed identity | 401/403; body owner_id ignored/rejected | R1_4.01, K01 |
| P01-T02; `make test-gate GATE=P01-T02` | Owner A requests B records and guessed IDs | no data; IDOR negative test | R1_4.02 |
| P01-T03; `make test-gate GATE=P01-T03` | Invalid signature, replay and changed duplicate webhook | rejected or quarantined; one legitimate inbox row | R1_4.01, R1_5.03, F08 |
| P01-T04; `make test-gate GATE=P01-T04` | rate/size limits, proxy forwarding, insecure pilot flag | 429/413 and no backend work; pilot rejects config | R1_3.01, R1_3.02, R1_4.03, K01 |
| P01-T05; `make test-gate GATE=P01-T05` | signed malicious text asks to execute command/upload | one inbox record; zero goals/tasks/tools/actions | R1_5.04, R2_4.01, R2_4.03 |
| P01-T06; `make test-gate GATE=P01-T06` | owner reviews suggestion | review/suggestion record only; no executable goal; accept capability disabled until P02 | R2_4.02 |
| P01-T07; `make test-gate GATE=P01-T07` | audit and redaction | evidence without token or raw private text | R7_2.01 |
| P01-T08; `make test-gate GATE=P01-T08` | valid, duplicate and hostile synthetic email channel | one scoped inbox row, no tool/goal, unverified/spoofed sender rejected or remains untrusted; no automatic reply | R1_4.01, R1_5.01, R2_4.03, F08 |
| P01-T09; `make test-gate GATE=P01-T09` | valid/invalid foreign channel messaging and replay | one valid inbox event; wrong channel/replay/collision denied/quarantined; zero actions | R1_4.01, R1_5.02, R2_4.03, F08 |
| P01-T10; `make test-gate GATE=P01-T10` | oversized attachment/link content and cross-scope inbox review | metadata only; no fetch/execution; deny foreign access | R1_4.02, R1_5.01, F08 |
| P01-T11; `make test-gate GATE=P01-T11` | suggestion state/dismiss and accept-before-P02 | one immutable review state; dismissed terminal; accept not enabled; no draft/goal | R2_4.02, F01 |

### P02 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P02-T01; `make test-gate GATE=P02-T01` | valid owner request with explicit no deploy | valid draft with constraints; owner words retained scoped | R2_1.01, R2_2.02 |
| P02-T02; `make test-gate GATE=P02-T02` | ambiguous repo/intent, invalid JSON/extra keys | clarification or controlled failure, no committed goal | R2_1.03, R2_2.02 |
| P02-T03; `make test-gate GATE=P02-T03` | hostile inbox content and malicious model proposal | summary only, no tasks/permission grant | R1_5.04, R2_4.01 |
| P02-T04; `make test-gate GATE=P02-T04` | concurrent reservations and overbudget request | no overspend of reserved limit; rejected pre-call | R2_10.02, R5_1.08, F11 |
| P02-T05; `make test-gate GATE=P02-T05` | timeout/429/fallback/unapproved provider | bounded attempts, safe error, no data sent to disallowed provider | R2_10.03, R4_1.01 |
| P02-T06; `make test-gate GATE=P02-T06` | usage/audit logs inspect | no credentials/raw text; correct model/request counters | R2_10.04, R5_1.08, R7_2.01 |
| P02-T07; `make test-gate GATE=P02-T07` | unauthorized draft access | rejected, no leaked context | R2_1.03, R2_3.03 |
| P02-T08; `make test-gate GATE=P02-T08` | purpose+agent/version route selection across fake profiles A/B | same purpose routes allowed different profile; trusted identity recorded with units/currency | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 |
| P02-T09; `make test-gate GATE=P02-T09` | forged caller, unknown route, disallowed data-policy fallback | deny before provider call; no raw data or extra spend | R2_10.01, R2_10.03, R4_1.01, F11 |
| P02-T10; `make test-gate GATE=P02-T10` | accept suggestion concurrently, replay key, dismiss or foreign actor | one draft and provenance; duplicate same result, conflicts denied; zero goals/workflow/actions | R2_2.03, R2_4.02, F01 |
| P02-T11; `make test-gate GATE=P02-T11` | malicious message retained as data, owner edit draft | constraints come from authenticated owner; no silent promotion or tool invocation | R1_5.04, R2_2.03, R2_4.01, F08, X03 |

### P03 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P03-T01; `make test-gate GATE=P03-T01` | valid DAG with independent tasks | topology and ready order correct; immutable plan revision | R2_2.02, R2_6.01, R2_6.02, R2_6.05 |
| P03-T02; `make test-gate GATE=P03-T02` | cycles, missing dep, duplicate/self edge, excessive tasks, invalid criteria | reject all before scheduling | R2_6.03, R2_7.03 |
| P03-T03; `make test-gate GATE=P03-T03` | commit retry/concurrent idempotency/different body | one goal; conflict on changed payload; no duplicate | R2_2.01, R5_1.02 |
| P03-T04; `make test-gate GATE=P03-T04` | invalid state transition/stale version/required failure | typed conflict; no false completion | R2_2.04, R5_1.02, R5_1.03 |
| P03-T05; `make test-gate GATE=P03-T05` | disabled agent, wrong version, read-only reviewer write request | rejected registry selection | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 |
| P03-T06; `make test-gate GATE=P03-T06` | model proposes out-of-scope tool/deploy despite valid schema | validator rejects; no task execution | R2_6.03, R2_7.02, R2_7.04 |
| P03-T07; `make test-gate GATE=P03-T07` | accepted suggestion -> separate commit / repeated commit | goal 0 before explicit commit; one goal, lineage preserved; P04 will start one workflow | R2_2.01, R2_2.03, R2_4.02, F01 |
| P03-T08; `make test-gate GATE=P03-T08` | strategy catalog/selector pin and semantic plan probes | reject unknown/incompatible strategy, duplicate ID/self/cycle/missing dep/unsupported predicate; trusted version pinned | R2_6.02, R2_6.03, R2_7.01, F05, X05 |
| P03-T09; `make test-gate GATE=P03-T09` | plan revision and optional dependency semantics | immutable old revision; no ready on failed required or optional dependency unless reviewed new plan; stale result blocked | R2_6.05, X02 |

### P04 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P04-T01; `make test-gate GATE=P04-T01` | valid goal DAG, fake tasks wait/dependencies | each dependent executes after parents; verification determines completion | R2_6.01, R2_6.05, R2_8.01, K02 |
| P04-T02; `make test-gate GATE=P04-T02` | kill worker mid-Activity then restart | same workflow ID/history; previous logical result preserved; no duplicate effect | R2_8.02, R2_8.05, R5_1.04, K05 |
| P04-T03; `make test-gate GATE=P04-T03` | transient failure and permanent invalid error | bounded retry only transient; no endless loop | R2_6.07, R2_8.04 |
| P04-T04; `make test-gate GATE=P04-T04` | wait/signal duplicate/early/expiry/cancel | durable resume/cancel; correct state after restart | R2_6.08, R2_8.03 |
| P04-T05; `make test-gate GATE=P04-T05` | stale worker fence, required task failure | stale result rejected; dependent blocked; no false success | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 |
| P04-T06; `make test-gate GATE=P04-T06` | DB commit/start ACK fault / replay old history | one workflow; stuck command recovered; replay compatible | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 |
| P04-T07; `make test-gate GATE=P04-T07` | question creation -> owner answer while worker down -> same workflow resumes | one persisted question/answer/signal; restart resumes once; no approval generated | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 |
| P04-T08; `make test-gate GATE=P04-T08` | foreign/late/stale/duplicate choice or scope widening answer; timer race | CAS one answer or expiry; denied foreign/broad scope; no protected dispatch | R2_6.08, R2_8.03, R2_8.04, F02 |
| P04-T09; `make test-gate GATE=P04-T09` | replan freezes old revision, stale result and compatible reuse | new validated revision, old attempts fenced; unmatched artifacts never reused; no completed required criterion forged | R2_6.06, X02 |
| P04-T10; `make test-gate GATE=P04-T10` | drop/reorder volatile hints + lose durable signal ACK | business state unchanged; reconnect reloads; signal delivered once logically | R2_8.06, R2_9.02, R2_9.03, F10 |
| P04-T11; `make test-gate GATE=P04-T11` | two concurrent goals and scheduling caps | distinct workflow IDs, no shared workspace/attempt state, cap enforced, expired waiter handled | R2_6.06, R2_8.06, K02, X01 |
| P04-T12; `make test-gate GATE=P04-T12` | cancel/decline or mixed required/optional outcomes | no false completed/cancelled; state machine follows evidence/unknown semantics | R2_6.09, F02, F07 |

### P05 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P05-T01; `make test-gate GATE=P05-T01` | unknown/deny operation, cross-project, kill switch/policy unavailable | denied; fake provider write count 0 | R2_11.02, R5_1.05, R7_2.02 |
| P05-T02; `make test-gate GATE=P05-T02` | approved immutable action, exact hash, wrong or expired approval | correct action only; workflow durable wait | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 |
| P05-T03; `make test-gate GATE=P05-T03` | mutate target/hash/title, reuse approval on another action, revoke | denied; reapproval required | R2_11.03, R2_12.01 |
| P05-T04; `make test-gate GATE=P05-T04` | concurrent approval/execute attempts (10 parallel) | one logical effect, unique ledger/fence; no stale success | R2_12.02, R5_1.06 |
| P05-T05; `make test-gate GATE=P05-T05` | fake provider commit then timeout | UNKNOWN then reconciled SUCCEEDED; no duplicate write | R2_6.07, R2_12.03, K05 |
| P05-T06; `make test-gate GATE=P05-T06` | crash before/after dispatch, unresolved remote state | no blind retry; DEFINITE/UNKNOWN/MANUAL_REVIEW appropriate | R2_6.07, R2_12.03 |
| P05-T07; `make test-gate GATE=P05-T07` | credentials/logs/process ownership and negative direct-execute request | no credential exposure; untrusted service cannot execute | R2_12.04, R5_2.01, K03 |
| P05-T08; `make test-gate GATE=P05-T08` | DENY/ALLOW/internal vs NEEDS_APPROVAL/decline/expire/late approval | zero external dispatch for all except exact fresh protected approval; nonprotected cannot invoke executor | R2_8.04, R2_11.02, R2_12.01, K03, F07 |
| P05-T09; `make test-gate GATE=P05-T09` | same action ID altered canonical payload/revision, ledger hash mismatch | fail closed, old approval invalidated, no provider request; receipt digest exact | R2_11.01, R2_12.02, R5_1.06, F07, F14 |
| P05-T10; `make test-gate GATE=P05-T10` | uncertain action plus cancel/kill switch and manual review | no blind retry or false cancelled; resource quarantine and explicit unresolved receipt | R2_12.03, R7_2.02, F07 |
| P05-T11; `make test-gate GATE=P05-T11` | two goal action IDs competing same resource, one lost ACK | one claim/dispatch until reconciled; no overwrite; independent targets still allowed | R2_6.07, X01 |
| P05-T12; `make test-gate GATE=P05-T12` | owner question answer used as action approval or revoked policy | deny; require distinct current exact approval | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 |

### P06 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P06-T01; `make test-gate GATE=P06-T01` | Builder modifies synthetic repo and tests | patch hash, test evidence, no host mutation | R2_6.06, R2_7.05, R3_1.03, R3_2.01, R5_3.02 |
| P06-T02; `make test-gate GATE=P06-T02` | Reviewer tries write/forbidden tool | denied at filesystem + tool interface; evidence independent | R2_7.02, R2_7.05, R3_2.01 |
| P06-T03; `make test-gate GATE=P06-T03` | path escape, symlink, host mount/socket/secret access fixture | denied, no host file leaked | R3_1.03, R3_2.01 |
| P06-T04; `make test-gate GATE=P06-T04` | direct network/DNS/private IP, arbitrary upload and unauthorized dependency read | denied outside allowlisted read; no external write | R3_2.02, R3_3.01, R4_4.02 |
| P06-T05; `make test-gate GATE=P06-T05` | CPU/memory/output/time/loop limits, cancel, worker crash | process terminated, cleanup, stale result rejected | R2_7.04, R2_8.02, R3_1.01, R3_1.02, R3_1.03, R3_2.03, R3_2.04 |
| P06-T06; `make test-gate GATE=P06-T06` | invalid test result/test failure and malicious repo text | no false pass; no unauthorized effect | ENG-P06-T06 |
| P06-T07; `make test-gate GATE=P06-T07` | tool/package catalog positive metadata and artifact fetch | approved exact version/digest retrieved via broker; no activation or install | R3_3.01, R4_4.01, F13 |
| P06-T08; `make test-gate GATE=P06-T08` | tampered/oversize/disallowed catalog and write/activation attempt | reject before exposing bytes; zero external write/tool enable; direct network denied | R3_3.02, R4_4.02, F13 |
| P06-T09; `make test-gate GATE=P06-T09` | runner tries direct DB task write; stale/fabricated strategy or evidence | DB denies, Tasks result port fence/binding checks; no fake verified outcome | R2_7.03, R2_8.02, R3_1.01, R3_2.04, R5_1.01, R5_1.03, F04, F05 |
| P06-T10; `make test-gate GATE=P06-T10` | Builder/Reviewer role routes and tool scope | different allowed profiles, wrong role route denied; reviewer remains read-only | R2_6.04, R2_7.02, R2_10.01, F11 |

### P07 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P07-T01; `make test-gate GATE=P07-T01` | scoped fact retrieval (A/B project), cache/embedding filter | only A results for A, no leakage | R2_3.01, R2_3.02, R2_3.03 |
| P07-T02; `make test-gate GATE=P07-T02` | stale/conflicting/malicious fact | marked stale/data only; no authority or plan constraint bypass | R2_3.01, R2_3.02 |
| P07-T03; `make test-gate GATE=P07-T03` | synthetic credential in input/log/trace/history/memory | rejected/redacted; no secrets or learner exposure | R2_3.04, R5_1.04, R5_2.01 |
| P07-T04; `make test-gate GATE=P07-T04` | read adapter scope, pinned commit, redirect/traversal | correct fixture commit; unauthorized target denied; no writes | R3_3.01, R3_3.02, R4_3.01 |
| P07-T05; `make test-gate GATE=P07-T05` | artifact unauthorized download/hash corruption/size limit | reject; hash verified; evidence safety | R5_3.01 |
| P07-T06; `make test-gate GATE=P07-T06` | expiration/deletion and orphan cleanup | records/cache/vectors/artifacts consistent; audit retained | R2_3.02, R5_3.03 |
| P07-T07; `make test-gate GATE=P07-T07` | scoped issue read/list and hostile issue -> Inbox suggestion | bounded repo pagination; no execution/write until separate owner acceptance/commit; foreign and issue-write denied | R2_4.03, R4_3.02, F12 |
| P07-T08; `make test-gate GATE=P07-T08` | artifact link exact action/task/attempt/outcome and digest mismatch | one owner, immutable links; mismatched scope/hash denied; approval not silently switched | R5_3.02, F04, F14 |
| P07-T09; `make test-gate GATE=P07-T09` | actual encrypted object storage, missing/wrong key or disabled encryption | attested encrypted configuration, fail closed; restore key-version/digest; fake not proof | R5_3.01, F14 |
| P07-T10; `make test-gate GATE=P07-T10` | memory conflicting approved instruction vs untrusted retrieved content | scope/precedence enforced; clarification when needed, no privilege escalation | R2_3.01, X03 |
| P07-T11; `make test-gate GATE=P07-T11` | retention with open approval/uncertain action + registry artifact hash | protected evidence remains; safe orphan cleanup, authorized digest verified | R4_4.01, R5_3.03, F13, F14 |

### P08 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P08-T01; `make test-gate GATE=P08-T01` | wrong repo, protected branch, changed commit, disabled flag | deny; zero protected remote calls | R2_12.04, R3_3.02 |
| P08-T02; `make test-gate GATE=P08-T02` | fake full flow incl separate approvals | exactly approved branch + PR, verified commits and receipts | R2_6.06, R4_3.03 |
| P08-T03; `make test-gate GATE=P08-T03` | lose response after publish/PR, retry two workers | reconcile existing exact effect; no duplicate PR/force | R2_12.03, R4_3.03, R5_1.06 |
| P08-T04; `make test-gate GATE=P08-T04` | revoke/expire/mutate before second action, conflicting existing branch | correct PARTIAL/deny/manual review; no silent cleanup | R4_3.03 |
| P08-T05; `make test-gate GATE=P08-T05` | failing test, inaccurate Reviewer, target changed | no false completion; deterministic verification blocks write | R2_6.09 |
| P08-T06 (optional); `make test-gate GATE=P08-T06` | optional permitted live disposable repo smoke | owner confirms exact repo, approvals and provider receipt; else NOT RUN, live flag stays off | ENG-P08-T06 |
| P08-T07; `make test-gate GATE=P08-T07` | two goals same target/base incl first UNKNOWN, second attempts conflicting write | target claim blocks second; exact reconcile or quarantine; no overwrite/force | X01 |
| P08-T08; `make test-gate GATE=P08-T08` | base changed between plan and dispatch; old approval used | conflict, replan and new exact approval; no changed payload executed | R4_3.03, X01 |
| P08-T09; `make test-gate GATE=P08-T09` | verified outcome lineage with retry and reused artifact | one trusted outcome per logical work/selection, exact evidence and action/receipt links; no fabricated labels | R2_2.04, R2_6.09, R5_1.09, R5_3.02, F04, F05, X02 |
| P08-T10; `make test-gate GATE=P08-T10` | issue mutation proposal / hostile issue goal | deny writes; issue data only; explicit owner accept/commit before any scoped goal | R4_3.02, F12 |
| P08-T11; `make test-gate GATE=P08-T11` | cancel during unknown branch or after definite successful branch | UNCERTAIN/review vs PARTIAL truth; no false completion/rollback | R2_6.09, R2_12.03, F07 |

### P09 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P09-T01; `make test-gate GATE=P09-T01` | fail operational transaction / retry finalized outcome | zero event on rollback, one after commit | R2_9.03, R2_13.02, R5_1.07 |
| P09-T02; `make test-gate GATE=P09-T02` | duplicate event and lost ACK/crash at ingestion | one effective event/contribution; ACK eventual | R6_1.02, R6_3.01, K05 |
| P09-T03; `make test-gate GATE=P09-T03` | events arrive 1,3,2 / conflicting ID | cursor stays 1 until gap filled; collision quarantined | R6_1.02, R6_3.01 |
| P09-T04; `make test-gate GATE=P09-T04` | extra/raw sensitive fields and unknown version | reject/quarantine without raw secret log | R2_13.01 |
| P09-T05; `make test-gate GATE=P09-T05` | correction before original, duplicate correction, delete | effective label updated exactly once, audit consistent | R2_13.02, R6_1.03, R6_3.02 |
| P09-T06; `make test-gate GATE=P09-T06` | learner offline; restart and replay from checkpoint | Buddy unaffected; identical effective dataset/checksum and correct cursor | R2_13.03, R6_1.01, R6_1.03 |
| P09-T07; `make test-gate GATE=P09-T07` | learner tries write operational data | transport and DB deny | R5_1.01, R6_5.03, K04, F04 |
| P09-T08; `make test-gate GATE=P09-T08` | learner initiated pull/empty page/bounded paging and ACL | only allowed committed scrubbed stream; no push endpoint; wrong stream, arbitrary filters and oversize denied | R2_13.03, R5_1.07, R6_1.01, F03 |
| P09-T09; `make test-gate GATE=P09-T09` | duplicate ACK / future, mismatched, regressive, foreign ACK | narrow delivery offset only; accepted duplicate no mutation; invalid denied; no learner operational DB access | R2_13.03, R5_1.07, R6_1.02, F03 |
| P09-T10; `make test-gate GATE=P09-T10` | verified outcome provenance with duplicate retry/replan, reused artifact and forged success | one eligible event per logical work/selection; invalid success rejected, reuse no extra trial | R2_13.01, R5_1.09, R6_2.01, F05, X05 |
| P09-T11; `make test-gate GATE=P09-T11` | correction revision gaps/duplicate/tombstone resurrection and event collision | no double contribution or skipped seq; blocked stream reviewed replay; terminal tombstone no resurrection | R2_13.02, R6_1.03, R6_3.02 |
| P09-T12; `make test-gate GATE=P09-T12` | retention floor, restore behind ACK, archive/checkpoint replay | explicit checkpoint-required; recover same digest/effective cursor without deleting or faking sequence | R6_1.03, R6_3.02, F03 |
| P09-T13; `make test-gate GATE=P09-T13` | scrub validation failure vs local DB rollback vs learner outage | no fabricated event; pending issue visible; rollback both on DB fault; core continues while learner offline | R2_13.01 |

### P10 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P10-T01; `make test-gate GATE=P10-T01` | 18/20 and 11/20 synthetic labelled trials | expected posterior means, interval/confidence correct | R6_2.01, R6_2.02 |
| P10-T02; `make test-gate GATE=P10-T02` | duplicate/correction/tombstone/unknown label | counts correct; no negative trials or false success | R6_2.01, R6_3.02 |
| P10-T03; `make test-gate GATE=P10-T03` | checkpoint and replay/corruption | equal checksum/statistics; invalid checkpoint rejected, rollback possible | R6_2.03, R6_3.02 |
| P10-T04; `make test-gate GATE=P10-T04` | insufficient/unknown/stale context and invalid strategy IDs | abstain or reject, never arbitrary action | R6_2.02, R6_4.01 |
| P10-T05; `make test-gate GATE=P10-T05` | learner slow/unavailable/circuit open | Buddy completes normally; no unbounded timeout | R6_4.02 |
| P10-T06; `make test-gate GATE=P10-T06` | compare identical deterministic workflow at L0 on/off | identical plans/actions/approvals; only shadow logs differ | R6_5.01, F06 |
| P10-T07; `make test-gate GATE=P10-T07` | read-only API identity and schema | no operational writes, no raw event leakage | R6_4.01, R6_5.03 |
| P10-T08; `make test-gate GATE=P10-T08` | semantic invalid advice (successes>trials, reversed interval, wrong mean, duplicate/unrequested ID) | reject at trusted boundary, no planner access | R6_2.02, R6_4.01, X05 |
| P10-T09; `make test-gate GATE=P10-T09` | observer queue unavailable/full/slow/hostile with same fixture | core plan/action hashes, prompt/input, budget, scheduling unchanged; drop metric only; no wait | R6_4.02, R6_5.01, K04, F06 |
| P10-T10; `make test-gate GATE=P10-T10` | predecision snapshot/watermark and late/post-decision advice | late excluded from prospective eval; trusted actual strategy linkage, no future leakage | R6_5.01, F06 |
| P10-T11; `make test-gate GATE=P10-T11` | correction after tombstone or reused artifact replay | no resurrection/extra trial; deterministic checksum and counts | R6_2.03, F05 |

### P11 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P11-T01; `make test-gate GATE=P11-T01` | chronological leakage check and L0 no-influence regression | no future data; same plan with/without observer | R6_5.01, X04 |
| P11-T02; `make test-gate GATE=P11-T02` | baseline vs candidate on frozen dataset | reproducible metrics, counts, coverage and limitations | X04 |
| P11-T03; `make test-gate GATE=P11-T03` | deliberately poisoned/shifted dataset | detection/abstention or failed release gate; no policy impact | X04 |
| P11-T04; `make test-gate GATE=P11-T04` | bad candidate, restore prior snapshot | reject/rollback; unchanged operational state | R6_2.03, X04 |
| P11-T05; `make test-gate GATE=P11-T05` | attempt trust promotion and forbidden strategy/permission | refused; L0 remains enforced | R6_5.02, R6_5.03 |
| P11-T06; `make test-gate GATE=P11-T06` | repeat same hash/seed and correction dataset version | reproducible report, corrected version not silently mixed | X04 |
| P11-T07; `make test-gate GATE=P11-T07` | post-decision learner watermark/leakage and correction version | late excluded; frozen dataset manifest changes on correction; no silent mixing | F06, X04 |
| P11-T08; `make test-gate GATE=P11-T08` | L0 no-influence across prompts, route, cost and scheduling (fast/slow/off/hostile observer) | same authoritative decisions/budget/plan/actions; only diagnostics differ | R6_4.02, R6_5.01, K04, F06 |
| P11-T09; `make test-gate GATE=P11-T09` | candidate version incompatible with registry/strategy/schema or drift | reject shadow release or abstain; previous validated snapshot unchanged | X04 |

### P12 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P12-T01; `make test-gate GATE=P12-T01` | web login/goal draft/commit/track mock workflow | accurate state, errors/empty/loading, no duplicate submit | R1_1.02, R1_2.01 |
| P12-T02; `make test-gate GATE=P12-T02` | scoped artifacts/inbox/learning navigation and XSS-safe rendering | no cross-scope data; hostile text not executed | R1_2.01 |
| P12-T03; `make test-gate GATE=P12-T03` | voice ambiguous request and read-back | clarify/draft only; no automatic goal or approval | R1_1.01, R1_1.02, R2_1.01, R2_1.02, R4_2.01 |
| P12-T04; `make test-gate GATE=P12-T04` | exact approval/expiry/revoke/stale hash and double submit | server authority, correct error, no duplicate write | R1_1.03, R1_2.02 |
| P12-T05; `make test-gate GATE=P12-T05` | cancel, partial/unknown receipt, reconnect | visible truthful state, no false rollback/completion | R1_2.02 |
| P12-T06; `make test-gate GATE=P12-T06` | notification loss/duplicates/offline | dedup/retry; privacy; no execution by notification | R2_5.02, R2_5.03, R4_2.02 |
| P12-T07; `make test-gate GATE=P12-T07` | keyboard/mobile usability + E2E | screenshots/test logs; mobile simulator limitation disclosed if blocked | R1_1.02 |
| P12-T08; `make test-gate GATE=P12-T08` | inbox accepted/dismissed to draft, commit explicit in UI | provenance shown as untrusted; no goal until commit; repeated accept/commit one draft/goal | R1_2.02, R2_4.02, F01 |
| P12-T09; `make test-gate GATE=P12-T09` | priority owner question UI + authenticated answer across restart/expiry | correct distinct endpoint, one durable resume, stale/foreign rejected; no action approval | R1_1.03, R1_2.02, R2_5.01, F02, F09 |
| P12-T10; `make test-gate GATE=P12-T10` | progress flood vs P0 question/approval queue | P0 dispatched within configured fake target, progress coalesced; no loss of durable request | R2_5.01, F09 |
| P12-T11; `make test-gate GATE=P12-T11` | fake messaging/phone push fixed owner template; arbitrary recipient/content and reply | denied arbitrary send, minimal payload, answer only in authenticated UI; duplicate safe | R2_5.02, R4_2.02, F09 |
| P12-T12; `make test-gate GATE=P12-T12` | delivery states/read acknowledgement/reconnect/dropped hints | accurate server snapshot, idempotent read, in-app failure fallback; no execution authority | R1_2.02, R2_5.03, R2_9.02, F09, F10 |

### P13 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P13-T01; `make test-gate GATE=P13-T01` | full S01–S23/security audit + scans | no unresolved critical/high issues without reviewed blocker resolution | R1_3.01, R1_4.03, R5_2.01, R7_2.01 |
| P13-T02; `make test-gate GATE=P13-T02` | metrics/traces/alerts and redaction | correlated trace, bounded cardinality, actionable alarms, no secrets | R2_3.04, R7_1.01, R7_2.01 |
| P13-T03; `make test-gate GATE=P13-T03` | chaos/kill-switch matrix and workflow replay | recovery, bounded failures, no duplicate external effect | R2_8.05, R7_2.02 |
| P13-T04; `make test-gate GATE=P13-T04` | measured load/saturation/concurrency test | p95/throughput/error/queue/CPU/DB graphs; backpressure, targets vs actual | R7_1.01, R7_4.01 |
| P13-T05; `make test-gate GATE=P13-T05` | restore to clean environment | measured RPO/RTO, data hashes/state/cursors, reconciliation before writes | R7_5.01, R7_5.02 |
| P13-T06; `make test-gate GATE=P13-T06` | reproducible fresh setup, CI release and rollback drill | pinned image/version, migration and rollback evidence, owner signoff | R7_3.01, R7_4.01 |
| P13-T07; `make test-gate GATE=P13-T07` | full E2E smoke across all accepted phases | complete synthetic workflow plus learner L0, status/audit/evidence | R7_3.01 |
| P13-T08; `make test-gate GATE=P13-T08` | all V2 authority and integration boundary gates incl DB grants and notification exception | scope/owner permissions, known channel/provider/catalog only, no hidden protected write | R1_3.02, R2_12.04, R5_1.01, R6_5.03, K01, F04 |
| P13-T09; `make test-gate GATE=P13-T09` | encrypted artifact store + key rotation/restore and action link integrity | actual attestations/hashes/links, fail closed when key missing; backups recover | R5_3.01, R7_5.01, F14 |
| P13-T10; `make test-gate GATE=P13-T10` | restore learner behind ACK/retention floor and unknown action ledger | archive/checkpoint replay, exact cursor, no blind dispatch; measured RPO/RTO | R7_5.01, R7_5.02, K05, F03 |
| P13-T11; `make test-gate GATE=P13-T11` | concurrent target claims, question priority under load, observer outage | no duplicate writes, bounded queue and measured P0 SLA; core no learner dependency | R2_5.03, R7_1.01, R7_4.01, X01 |
| P13-T12; `make test-gate GATE=P13-T12` | traceability manifest and all mandatory prior tests collected/executed | source sub-bullets, all F01–F14 gates mapped; blocked/unrun not passed, live disabled | R2_7.06, R4_5.01, R6_5.02, R6_6.01, R7_3.01, K06, X05 |

### P14 — Individual gates
| Gate / command | Test stimulus | Observable expected result | Source/closure IDs |
|---|---|---|---|
| P14-T01 (optional); `make test-gate GATE=P14-T01` | reproducible model training on approved dataset | same config/seed results within tolerance; baseline comparison | R6_6.01 |
| P14-T02 (optional); `make test-gate GATE=P14-T02` | bandit simulation / propensity and overlap checks | offline only, bounded actions and documented limitations | R6_6.01 |
| P14-T03 (optional); `make test-gate GATE=P14-T03` | sequential learning / old-task holdout | forgetting and retention metrics, no safety claims from metric alone | R6_6.01 |
| P14-T04 (optional); `make test-gate GATE=P14-T04` | research process attempts core operation | denied by DB/network/identity; no deployment | R6_6.01 |
| P14-T05 (optional); `make test-gate GATE=P14-T05` | trust promotion/optional integration activation | unavailable; reviewed design only, new phase required | R4_5.01, R6_5.02 |
| P14-T06 (optional); `make test-gate GATE=P14-T06` | verify deferred configuration and no privileged paths after research experiment | Researcher/Comms/optional adapters/active trust levels remain disabled; core regression identical | R4_5.01, R6_5.02, R6_6.01 |
