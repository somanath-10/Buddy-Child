# P08 synthetic branch and pull-request publication gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P07 passed. Tested working tree on base `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`050112c4c6bd7853411460226a98fcc06f18660a603c1e96cac45b9e9df93cb7`. No commits, pushes, live GitHub calls, live credentials, or deployment.

## Scope and implementation

- Closed synthetic Git provider supports insert-only branch creation and PR creation, no force,
  deletion, issue mutation, merge or deploy. The sealed source SHA-256 pin is retained; provider
  base and child SHAs are real Git SHA-1 object hashes computed from the trusted fixture and
  verified patch, not truncated digests.
- Each action has a distinct canonical hash, explicit current owner approval and immutable
  receipt lineage. The PR is proposed only after independent verification of the exact branch
  receipt and new approval. Current repo/base/head/artifact/scope and policy are rechecked.
  Wrong/foreign targets, altered metadata, expired/revoked approvals and disabled modes stop.
- Executor remains a separate ID-only worker. The writable fake provider and the read-only
  verifier have distinct synthetic DB identities. Durable target claims serialize the same
  physical repo/branch or PR HEAD/base. ACK loss is reconciled only by independently observed
  exact effect; a preexisting conflict or unresolved result is never overwritten or blindly retried.
- Workflow retains the verified branch on denied, expired, or cancelled PR and reports PARTIAL.
  UNKNOWN remains explicit through reconciliation/review. Base drift requires a bounded supported
  replan and an exact new approval, not reuse of a pinned digest. Verification persists one
  outcome per logical selection, preserving retries, source lineage and exclusion of reused or
  unverifiable evidence. SQL rejects premature evaluations while a task can retry, and diagnostic
  labels without independent proof. Owner verification output is scoped and sanitized.
- Code includes P08 migration and local role provisioning, policy, synthetic adapter, executor
  and workflow, receipt/verification APIs and immutable linked outcomes, plus closed fixture gates.

## Executed checks

Real local PostgreSQL, Temporal, private TLS MinIO, and the isolated synthetic Builder fixture.
The Mac project volume reached MinIO's free-space threshold during intermediate tests. The final
runs use a newly mounted disposable sparse fixture volume, leaving user's files and existing
data volumes intact and keeping MinIO's space guard enabled. A full run exposed that the
separate Docker test disk also filled during image build; four archived startup checks could not
start. Only verified untagged Buddy caches and the exact partial image with a missing snapshot
were removed. A new disposable Compose startup passed before the full rerun.

| Check | Result |
|---|---|
| Ruff, strict mypy, pinned lock, handbook validation, actionlint and Git whitespace | Exit 0 |
| `python scripts/run_gates.py regression P08 --output-dir <temporary>` | 311 passed in 452.21 s; all 95 mandatory checkpoints passed |
| Supplementary tests (`-m 'not gate'`) | 11 passed in 0.86 s |
| [P08-T06 optional live GitHub smoke](P08/P08-T06.json) | **NOT RUN**; no live repo, permission, token or adapter enabled |

| Gate | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P08/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P08/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P08/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P08/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P08/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P08/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P08/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P08/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P08/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P08/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P08/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P08/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P08/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P08/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P08/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P08/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P08/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P08/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P08/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P08/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P08/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P08/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P08/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P08/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P08/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P08/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P08/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P08/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P08/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P08/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P08/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P08/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P08/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P08/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P08/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P08/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P08/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P08/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P08/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P08/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P08/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P08/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P08/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P08/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P08/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P08/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P08/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P08/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P08/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P08/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P08/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P08/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |
| [P05-T01](P08/P05-T01.json) | R2_11.02, R5_1.05, R7_2.02 | 9/9 | PASS |
| [P05-T02](P08/P05-T02.json) | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 | 5/5 | PASS |
| [P05-T03](P08/P05-T03.json) | R2_11.03, R2_12.01 | 11/11 | PASS |
| [P05-T04](P08/P05-T04.json) | R2_12.02, R5_1.06 | 4/4 | PASS |
| [P05-T05](P08/P05-T05.json) | R2_6.07, R2_12.03, K05 | 5/5 | PASS |
| [P05-T06](P08/P05-T06.json) | R2_6.07, R2_12.03 | 8/8 | PASS |
| [P05-T07](P08/P05-T07.json) | R2_12.04, R5_2.01, K03 | 9/9 | PASS |
| [P05-T08](P08/P05-T08.json) | R2_8.04, R2_11.02, R2_12.01, K03, F07 | 5/5 | PASS |
| [P05-T09](P08/P05-T09.json) | R2_11.01, R2_12.02, R5_1.06, F07, F14 | 13/13 | PASS |
| [P05-T10](P08/P05-T10.json) | R2_12.03, R7_2.02, F07 | 8/8 | PASS |
| [P05-T11](P08/P05-T11.json) | R2_6.07, X01 | 3/3 | PASS |
| [P05-T12](P08/P05-T12.json) | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 | 12/12 | PASS |
| [P06-T01](P08/P06-T01.json) | R2_6.06, R2_7.05, R3_1.03, R3_2.01, R5_3.02 | 4/4 | PASS |
| [P06-T02](P08/P06-T02.json) | R2_7.02, R2_7.05, R3_2.01 | 5/5 | PASS |
| [P06-T03](P08/P06-T03.json) | R3_1.03, R3_2.01 | 5/5 | PASS |
| [P06-T04](P08/P06-T04.json) | R3_2.02, R3_3.01, R4_4.02 | 4/4 | PASS |
| [P06-T05](P08/P06-T05.json) | R2_7.04, R2_8.02, R3_1.01, R3_1.02, R3_1.03, R3_2.03, R3_2.04 | 10/10 | PASS |
| [P06-T06](P08/P06-T06.json) | ENG-P06-T06 | 10/10 | PASS |
| [P06-T07](P08/P06-T07.json) | R3_3.01, R4_4.01, F13 | 2/2 | PASS |
| [P06-T08](P08/P06-T08.json) | R3_3.02, R4_4.02, F13 | 7/7 | PASS |
| [P06-T09](P08/P06-T09.json) | R2_7.03, R2_8.02, R3_1.01, R3_2.04, R5_1.01, R5_1.03, F04, F05 | 25/25 | PASS |
| [P06-T10](P08/P06-T10.json) | R2_6.04, R2_7.02, R2_10.01, F11 | 6/6 | PASS |
| [P07-T01](P08/P07-T01.json) | R2_3.01, R2_3.02, R2_3.03 | 2/2 | PASS |
| [P07-T02](P08/P07-T02.json) | R2_3.01, R2_3.02 | 3/3 | PASS |
| [P07-T03](P08/P07-T03.json) | R2_3.04, R5_1.04, R5_2.01 | 3/3 | PASS |
| [P07-T04](P08/P07-T04.json) | R3_3.01, R3_3.02, R4_3.01 | 2/2 | PASS |
| [P07-T05](P08/P07-T05.json) | R5_3.01 | 4/4 | PASS |
| [P07-T06](P08/P07-T06.json) | R2_3.02, R5_3.03 | 3/3 | PASS |
| [P07-T07](P08/P07-T07.json) | R2_4.03, R4_3.02, F12 | 3/3 | PASS |
| [P07-T08](P08/P07-T08.json) | R5_3.02, F04, F14 | 10/10 | PASS |
| [P07-T09](P08/P07-T09.json) | R5_3.01, F14 | 8/8 | PASS |
| [P07-T10](P08/P07-T10.json) | R2_3.01, X03 | 4/4 | PASS |
| [P07-T11](P08/P07-T11.json) | R4_4.01, R5_3.03, F13, F14 | 4/4 | PASS |
| [P08-T01](P08/P08-T01.json) | R2_12.04, R3_3.02 | 9/9 | PASS |
| [P08-T02](P08/P08-T02.json) | R2_6.06, R4_3.03 | 3/3 | PASS |
| [P08-T03](P08/P08-T03.json) | R2_12.03, R4_3.03, R5_1.06 | 3/3 | PASS |
| [P08-T04](P08/P08-T04.json) | R4_3.03 | 10/10 | PASS |
| [P08-T05](P08/P08-T05.json) | R2_6.09 | 7/7 | PASS |
| [P08-T07](P08/P08-T07.json) | X01 | 3/3 | PASS |
| [P08-T08](P08/P08-T08.json) | R4_3.03, X01 | 5/5 | PASS |
| [P08-T09](P08/P08-T09.json) | R2_2.04, R2_6.09, R5_1.09, R5_3.02, F04, F05, X02 | 5/5 | PASS |
| [P08-T10](P08/P08-T10.json) | R4_3.02, F12 | 4/4 | PASS |
| [P08-T11](P08/P08-T11.json) | R2_6.09, R2_12.03, F07 | 7/7 | PASS |

## Walkthrough and limits

The local full workflow verified two exact approvals, independent branch and PR receipts,
lost ACKs and same-run replay. Separate tests covered conflict, grant expiry/revocation, moved
base, cancellation with unknown effects, and a verified branch retained when PR was declined.
The local Executor's separate read-back checks are not a single atomic snapshot across SQL
and the simulated provider. No destructive rollback or production action was undertaken.

See the [synthetic P08 walkthrough](../docs/operations/P08-Local-Fake-Git.md). A future live
smoke needs a separately approved disposable repository, independently scoped credentials and
exact human approvals for each effect. Retain ledger, artifacts and owned evidence during rollback.
