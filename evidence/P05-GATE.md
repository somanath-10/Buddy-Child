# P05 exact approvals and protected fake executor gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P04 passed. Tested local working tree on `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`94c6a925db54b0db06dc5f2a0d6c3e8067d75161b74e2a133ff39a33bb5361e0`. No commit, push, live provider, real repository effect, or deployment.

## What changed
- Strict canonical fake action, immutable full binding and digest, closed fixture scope and
  verified prerequisite evidence. Current scope, policy version, budget, expiry and kill switch
  are rechecked. Unknown or deploy/merge/delete operations never dispatch.
- Authenticated exact approval, decline and revoke use immutable decision IDs and transactional
  signals. An exact already verified decision replays as history, not a fresh grant. Owner
  questions are never action approvals. The scoped receipt API has no public execute endpoint.
- Dedicated Executor role and private queue, resource claims per exact target, durable attempt
  fencing, last-moment proof expiry checks, separate fake provider identity, and one immutable
  exact receipt. An unresolved effect remains quarantined and cannot be blindly retried.
  Only definitive no-effect plus a fresh current approval and budget can permit a bounded retry.
- Workflow distinguishes owner question and action approval waits, stores UNCERTAIN while
  reconciling, preserves durable cancellation, and settles only on a verified exact receipt or
  definite absence. Unconfirmed outcomes go to REQUIRES_REVIEW rather than false completion.
- Source includes policy modules, isolated Executor, local-only fake provider, P05 migration
  and grants, workflow integration, OpenAPI/runbook and phase-specific/focused regression tests.

Ten GPT-6.3 Astra Ultra agents rotated through implementation and review. Separate review led to
tests for proof expiration at dispatch, replay after completed work, in-flight revocation,
and durable UNCERTAIN during reconciliation. No policy or fake provider is enabled by default.

## Executed verification

Mac arm64, real disposable PostgreSQL, private real Temporal and synthetic effects only.

| Check | Result |
|---|---|
| Ruff lint and formatting | Exit 0, clean |
| strict mypy | Exit 0 |
| package/contract validator and dependency lock | Exit 0, 29/29 schema example pairs |
| Full gate runner `regression P05` | Exit 0; 182 gate tests passed in 186.20 s across 64 mandatory checkpoints. All 11 supplementary unmarked tests passed separately; 193 distinct tests total. |

| Gate | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P05/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P05/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P05/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P05/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P05/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P05/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P05/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P05/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P05/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P05/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P05/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P05/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P05/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P05/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P05/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P05/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P05/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P05/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P05/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P05/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P05/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P05/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P05/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P05/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P05/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P05/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P05/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P05/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P05/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P05/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P05/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P05/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P05/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P05/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P05/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P05/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P05/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P05/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P05/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P05/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P05/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P05/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P05/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P05/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P05/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P05/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P05/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P05/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P05/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P05/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P05/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P05/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |
| [P05-T01](P05/P05-T01.json) | R2_11.02, R5_1.05, R7_2.02 | 9/9 | PASS |
| [P05-T02](P05/P05-T02.json) | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 | 5/5 | PASS |
| [P05-T03](P05/P05-T03.json) | R2_11.03, R2_12.01 | 11/11 | PASS |
| [P05-T04](P05/P05-T04.json) | R2_12.02, R5_1.06 | 4/4 | PASS |
| [P05-T05](P05/P05-T05.json) | R2_6.07, R2_12.03, K05 | 5/5 | PASS |
| [P05-T06](P05/P05-T06.json) | R2_6.07, R2_12.03 | 8/8 | PASS |
| [P05-T07](P05/P05-T07.json) | R2_12.04, R5_2.01, K03 | 9/9 | PASS |
| [P05-T08](P05/P05-T08.json) | R2_8.04, R2_11.02, R2_12.01, K03, F07 | 5/5 | PASS |
| [P05-T09](P05/P05-T09.json) | R2_11.01, R2_12.02, R5_1.06, F07, F14 | 13/13 | PASS |
| [P05-T10](P05/P05-T10.json) | R2_12.03, R7_2.02, F07 | 8/8 | PASS |
| [P05-T11](P05/P05-T11.json) | R2_6.07, X01 | 3/3 | PASS |
| [P05-T12](P05/P05-T12.json) | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 | 12/12 | PASS |

## Local walkthrough and boundaries

A separate isolated fake-executor profile brought up database, Temporal, relay, worker, executor,
gateway and edge. The demo rejected a wrong hash while the owner receipt still showed NOT_STARTED.
The exact approval returned the same decision on replay, produced one immutable fake receipt on
attempt 1, and the goal completed. The separate fixture store contained exactly one effect.

A revoke or kill switch blocks a send before the final EXECUTING commit. After that commit it can
race dispatch or response, so accounting must preserve the witnessed result, not assume a safe
cancel or attempt a repeat. The in-flight regression records one effect and no additional calls.
These are local synthetic boundaries, not a claim about a real provider's eventual consistency,
production permissions, or deployment readiness.

See [P05 local walkthrough](../docs/operations/P05-Local-Executor.md). Stop only the disposable
profile and retain named volumes; do not delete unresolved ledger history or force a downgrade.
