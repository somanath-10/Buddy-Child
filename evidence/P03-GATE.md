# P03 goals, plans, and task selection gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P02 passed. Tested local working tree on `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256 `574106341d6be55a0edace03f9568935e31e5aadf73bb64226c8cb8139e7c7e4`. No commit, push, live model, task execution, or hosted CI.

## Scope

P03 adds explicit owner goal commit, one goal per draft, immutable approved-draft version and digest, source lineage, project-bound validated DAGs, and trusted strategy and registry pins. A successful commit freezes the draft and still returns the same goal when replayed with the exact key and payload. Plans publish task and strategy records atomically with scoped foreign keys, strictly increasing revisions, fixed scope, typed predicates and no worker dispatch. Unsupported fixture scopes, unrecognized goal criteria, invalid graphs and denied capabilities fail closed.

Changed files include `src/buddy/goals/`, `plans/`, `tasks/`, `capability_registry/`, fake planner routing, gateway/auth composition, owner-event audit types, additive migration `0004_goals_planning`, P03 tests, and earlier phase compatibility. The Ultra review caught and the team corrected task pin authority, skipped revision/scope fencing, and noneditable committed drafts.

## Executed checks

macOS arm64 with Colima Docker 29.5.2, Python 3.12.13, and disposable PostgreSQL. All commands exited 0 on the final run.

| Command | Result |
|---|---|
| Ruff lint and format over source, migrations, tests and gate scripts | Lint clean; 78 files formatted |
| mypy with temporary cache | No issues in 68 source files |
| `python scripts/check_package.py` | 29/29 schema/example pairs and all handbook fixture checks passed |
| `python scripts/run_gates.py regression P03 --output-dir <temporary>` | 68 tests passed in 45.93s; 40 mandatory checkpoints passed |

| Gate | Requirements | Passed / collected | Result |
|---|---|---:|---|
| [P00-T01](P03/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P03/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P03/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P03/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P03/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P03/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P03/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P03/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P03/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P03/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P03/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P03/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P03/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P03/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P03/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P03/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P03/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P03/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P03/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P03/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P03/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P03/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P03/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P03/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P03/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P03/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P03/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P03/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P03/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P03/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P03/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P03/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P03/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P03/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P03/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P03/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P03/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P03/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P03/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P03/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |

## Local walkthrough

Rebuilt the isolated loopback stack. The synthetic scoped draft committed once and returned the same ID on replay; the draft became COMMITTED at version 2. The fixture plan reached VALIDATED revision 1 with two inert tasks and returned identical results on replay. Readiness returned 200. SQL confirmed revision `0004_goals_planning`, zero workflow commands, and zero task attempts. See the [P03 local walkthrough](../docs/operations/P03-Local-Goals.md).

## Limitations and recovery

No workflow worker, actual repo action, external approval or deployment in this phase. P04 will own durable start and verified execution. No load benchmark or production claim. Stop only the demo stack and retain volumes; a destructive downgrade is refused to preserve committed goals. Use an explicitly reviewed backup/restore for rollback of non-disposable data.
