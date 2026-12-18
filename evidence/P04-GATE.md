# P04 Temporal workflow and recovery gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P03 passed. Tested working tree based on `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`d874980e118a61ab9c6e4d7524b764eb8e784ab371a4e5754f518c160f97ab97`. No commit, push, external notification, real repository task, protected
action, or hosted deployment. The real Temporal server and PostgreSQL ran as disposable local services.

## Scope and changes

- Private Temporal CLI 1.10.2 (embedded server 1.32.3, digest-pinned) and Python SDK 1.38.0.
  Opt-in Docker Compose profile with separate worker, relay, internal-only networks and
  per-role credentials. Its history survives a server/container recreation.
- Explicit goal commit, cancellation and authenticated owner answers append their durable
  commands transactionally. Pre-P04 committed goals are not backfilled. Volatile progress
  hints can be lost or reordered without changing authoritative database state.
- A goal has one stable workflow identity. An Activity cannot perform business writes until the
  durable start ACK binds its exact Temporal run. A start memo is correlation, not authentication.
  Relay reconciliation checks the exact queue, goal, stable command and run. It cannot auto-redrive
  an exhausted command; one exact local operator retry is allowed. Conflicts stay parked.
- Typed deterministic task references, bounded retries, version/fence checks, replan and evidence
  reuse, owner expiry, and mixed outcomes are verified. A lost worker or ACK never repeats a logical
  verified fake effect. If finalization cannot be confirmed after bounded durable waits, only that
  exact terminal run is reconciled to REQUIRES_REVIEW. No status is changed to success on uncertainty.
- Files include `src/buddy/workflows/`, scoped `owner_decisions/`, `tasks/`, `verification/`,
  `module_events/`, workflow API, local role provisioning, `0005_temporal_workflow` migration,
  P04 OpenAPI, Compose workflow profile, disposable fixtures and prior-phase compatibility.

Early integrated tests caught an event-loop blocking cancel fixture and a typed-error assertion
that was stale after repository fencing. The fixture was corrected and passed a 12-run cancellation
stress check. An independent Ultra review also prompted exact-run admission, bounded finalization
and reconciliation, explicit exhausted-command recovery, and a concurrent waiter-expiry test.
These changes were checked before final regression.

## Executed verification

Mac arm64, Python 3.12.13, Colima Docker 29.5.2, private disposable PostgreSQL and real Temporal.
The final runs did not use public endpoints or trusted production data.

| Check | Result |
|---|---|
| Ruff lint and formatting over source, migrations, tests and gate scripts | Exit 0, clean |
| strict mypy | Exit 0, no issues |
| package contract validator | Exit 0; 29/29 schema/example pairs |
| pinned dependency lock and Git whitespace checks | Exit 0 |
| `python scripts/run_gates.py regression P04 --output-dir <temporary>` | Exit 0; 122 tests passed, 11 outside gate selection, in 126.71 s; all 52 mandatory checkpoints passed. The expanded immutable-pin privilege assertion also passed in a separate focused run. |

| Gate | Requirement IDs | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P04/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P04/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P04/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P04/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P04/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P04/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P04/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P04/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P04/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P04/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P04/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P04/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P04/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P04/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P04/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P04/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P04/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P04/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P04/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P04/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P04/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P04/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P04/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P04/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P04/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P04/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P04/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P04/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P04/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P04/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P04/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P04/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P04/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P04/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P04/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P04/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P04/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P04/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P04/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P04/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P04/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P04/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P04/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P04/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P04/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P04/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P04/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P04/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P04/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P04/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P04/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P04/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |

## Local demo and recovery

The isolated Compose profile started database, Temporal, relay, worker, gateway and edge.
A synthetic committed goal entered owner wait. Replaying the exact authenticated answer
returned the same receipt. The workflow reached COMPLETED with two verified synthetic tasks.
Separate real tests killed a worker after a result write, restarted it on the same run, and
verified one logical effect per task and SDK replay. PostgreSQL role tests checked immutable
ACK binding and denied unauthorized access.

See [local workflow walkthrough](../docs/operations/P04-Local-Workflow.md). The narrow one-shot
redrive is only for an explicitly selected EXHAUSTED command on the same intact local Temporal
namespace. Do not reset counters or replace an unknown run. This phase did not prove a coordinated
production rollback or load target. Stop only the disposable profile, retaining named volumes;
restore both stores together in a reviewed rollback.
