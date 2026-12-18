# P10 statistical advice and L0 shadow gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P09 passed. Tested working tree on base `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`bdd86445546987b0392bd0a0229a3abbfee7722a43bc336e5c427c76c07ff94b`. No email, commits, pushes, real integrations, or deployment.

## Verified behavior

- The isolated learner updates exact, context/version-specific contributions and cursor in one
  transaction. Duplicate deliveries, correction reversals, excluded labels, rollback and terminal
  tombstones neither add false trials nor resurrect removed data.
- Versioned snapshots bind code, schema, policy, canonical counts, per-stream watermarks and
  immutable digests. Publication uses a separate post-commit visibility receipt; unverified,
  corrupt, stale or superseded model state cannot be used as prospective data or restored over a
  later tombstone. The approved opaque scope is explicit.
- Independent equal-tail validation verified the expected 19/22 and 12/22 Beta posterior means.
  For the 18/20 and 11/20 toy samples the 95% intervals were about [0.6962, 0.9695] and
  [0.3402, 0.7429]. Sparse, stale, incompatible and ambiguous situations abstain. These are
  synthetic observations, not evidence of causal improvement.
- The private read-only service uses scoped snapshots and bounded signed responses. Neither
  unbacked trial counts nor foreign-project or cross-scope diagnostics can persist. Invalid fields,
  ranks, counts, intervals and unsupported selectors are rejected. The core has no advice route
  or credentials; the new Compose smoke checked that at runtime and verified a signed safe
  abstention through the separate shadow service with no published snapshot.
- Six equal-input executions in real local Temporal used independent namespaces and cloned
  synthetic goals. Observer disabled, valid, slow, hostile, full, and unavailable modes had the
  same literal plan hash, action hashes and approval bindings, planner request, model budget,
  tool routing, and activity schedule. A backdated event in a later-published snapshot was not
  prospective. Queue drops are bounded in-memory counters with no synchronous log on the core path.
- A separate disposable Docker test VM provided enough storage without touching the existing
  Buddy demos or their volumes. The Mac's existing Docker default context was restored.

The first cumulative run on the new VM exposed a 28 ms host/guest clock difference: two
otherwise valid diagnostic requests were conservatively rejected. The final code takes the
pre-planning cutoff from the already-required PostgreSQL query, with no added round trip.
All six end-to-end cases passed against the new VM before the clean cumulative rerun.

## Executed checks

| Check | Result |
|---|---|
| Ruff, strict mypy, pinned lock, package validator, actionlint and Git whitespace | Exit 0 |
| `python scripts/run_gates.py regression P10 --output-dir <temporary>` | 373 passed in 457.52 s; all 119 mandatory checkpoints passed |
| Supplementary tests (`-m 'not gate'`) | 11 passed in 1.06 s |
| Private local shadow stack, observer/learner connectivity and separation | PASS |
| Optional live GitHub smoke | Not authorized or run; [P08-T06 record](P08/P08-T06.json) |

| Gate | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P10/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P10/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P10/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P10/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P10/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P10/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P10/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P10/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P10/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P10/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P10/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P10/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P10/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P10/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P10/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P10/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P10/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P10/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P10/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P10/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P10/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P10/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P10/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P10/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P10/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P10/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P10/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P10/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P10/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P10/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P10/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P10/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P10/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P10/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P10/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P10/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P10/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P10/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P10/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P10/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P10/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P10/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P10/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P10/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P10/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P10/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P10/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P10/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P10/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P10/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P10/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P10/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |
| [P05-T01](P10/P05-T01.json) | R2_11.02, R5_1.05, R7_2.02 | 9/9 | PASS |
| [P05-T02](P10/P05-T02.json) | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 | 5/5 | PASS |
| [P05-T03](P10/P05-T03.json) | R2_11.03, R2_12.01 | 11/11 | PASS |
| [P05-T04](P10/P05-T04.json) | R2_12.02, R5_1.06 | 4/4 | PASS |
| [P05-T05](P10/P05-T05.json) | R2_6.07, R2_12.03, K05 | 5/5 | PASS |
| [P05-T06](P10/P05-T06.json) | R2_6.07, R2_12.03 | 8/8 | PASS |
| [P05-T07](P10/P05-T07.json) | R2_12.04, R5_2.01, K03 | 9/9 | PASS |
| [P05-T08](P10/P05-T08.json) | R2_8.04, R2_11.02, R2_12.01, K03, F07 | 5/5 | PASS |
| [P05-T09](P10/P05-T09.json) | R2_11.01, R2_12.02, R5_1.06, F07, F14 | 13/13 | PASS |
| [P05-T10](P10/P05-T10.json) | R2_12.03, R7_2.02, F07 | 8/8 | PASS |
| [P05-T11](P10/P05-T11.json) | R2_6.07, X01 | 3/3 | PASS |
| [P05-T12](P10/P05-T12.json) | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 | 12/12 | PASS |
| [P06-T01](P10/P06-T01.json) | R2_6.06, R2_7.05, R3_1.03, R3_2.01, R5_3.02 | 4/4 | PASS |
| [P06-T02](P10/P06-T02.json) | R2_7.02, R2_7.05, R3_2.01 | 5/5 | PASS |
| [P06-T03](P10/P06-T03.json) | R3_1.03, R3_2.01 | 5/5 | PASS |
| [P06-T04](P10/P06-T04.json) | R3_2.02, R3_3.01, R4_4.02 | 4/4 | PASS |
| [P06-T05](P10/P06-T05.json) | R2_7.04, R2_8.02, R3_1.01, R3_1.02, R3_1.03, R3_2.03, R3_2.04 | 10/10 | PASS |
| [P06-T06](P10/P06-T06.json) | ENG-P06-T06 | 10/10 | PASS |
| [P06-T07](P10/P06-T07.json) | R3_3.01, R4_4.01, F13 | 2/2 | PASS |
| [P06-T08](P10/P06-T08.json) | R3_3.02, R4_4.02, F13 | 7/7 | PASS |
| [P06-T09](P10/P06-T09.json) | R2_7.03, R2_8.02, R3_1.01, R3_2.04, R5_1.01, R5_1.03, F04, F05 | 25/25 | PASS |
| [P06-T10](P10/P06-T10.json) | R2_6.04, R2_7.02, R2_10.01, F11 | 6/6 | PASS |
| [P07-T01](P10/P07-T01.json) | R2_3.01, R2_3.02, R2_3.03 | 2/2 | PASS |
| [P07-T02](P10/P07-T02.json) | R2_3.01, R2_3.02 | 3/3 | PASS |
| [P07-T03](P10/P07-T03.json) | R2_3.04, R5_1.04, R5_2.01 | 3/3 | PASS |
| [P07-T04](P10/P07-T04.json) | R3_3.01, R3_3.02, R4_3.01 | 2/2 | PASS |
| [P07-T05](P10/P07-T05.json) | R5_3.01 | 4/4 | PASS |
| [P07-T06](P10/P07-T06.json) | R2_3.02, R5_3.03 | 3/3 | PASS |
| [P07-T07](P10/P07-T07.json) | R2_4.03, R4_3.02, F12 | 3/3 | PASS |
| [P07-T08](P10/P07-T08.json) | R5_3.02, F04, F14 | 10/10 | PASS |
| [P07-T09](P10/P07-T09.json) | R5_3.01, F14 | 8/8 | PASS |
| [P07-T10](P10/P07-T10.json) | R2_3.01, X03 | 4/4 | PASS |
| [P07-T11](P10/P07-T11.json) | R4_4.01, R5_3.03, F13, F14 | 4/4 | PASS |
| [P08-T01](P10/P08-T01.json) | R2_12.04, R3_3.02 | 9/9 | PASS |
| [P08-T02](P10/P08-T02.json) | R2_6.06, R4_3.03 | 3/3 | PASS |
| [P08-T03](P10/P08-T03.json) | R2_12.03, R4_3.03, R5_1.06 | 3/3 | PASS |
| [P08-T04](P10/P08-T04.json) | R4_3.03 | 10/10 | PASS |
| [P08-T05](P10/P08-T05.json) | R2_6.09 | 7/7 | PASS |
| [P08-T07](P10/P08-T07.json) | X01 | 3/3 | PASS |
| [P08-T08](P10/P08-T08.json) | R4_3.03, X01 | 5/5 | PASS |
| [P08-T09](P10/P08-T09.json) | R2_2.04, R2_6.09, R5_1.09, R5_3.02, F04, F05, X02 | 5/5 | PASS |
| [P08-T10](P10/P08-T10.json) | R4_3.02, F12 | 4/4 | PASS |
| [P08-T11](P10/P08-T11.json) | R2_6.09, R2_12.03, F07 | 7/7 | PASS |
| [P09-T01](P10/P09-T01.json) | R2_9.03, R2_13.02, R5_1.07 | 1/1 | PASS |
| [P09-T02](P10/P09-T02.json) | R6_1.02, R6_3.01, K05 | 2/2 | PASS |
| [P09-T03](P10/P09-T03.json) | R6_1.02, R6_3.01 | 4/4 | PASS |
| [P09-T04](P10/P09-T04.json) | R2_13.01 | 17/17 | PASS |
| [P09-T05](P10/P09-T05.json) | R2_13.02, R6_1.03, R6_3.02 | 2/2 | PASS |
| [P09-T06](P10/P09-T06.json) | R2_13.03, R6_1.01, R6_1.03 | 1/1 | PASS |
| [P09-T07](P10/P09-T07.json) | R5_1.01, R6_5.03, K04, F04 | 4/4 | PASS |
| [P09-T08](P10/P09-T08.json) | R2_13.03, R5_1.07, R6_1.01, F03 | 5/5 | PASS |
| [P09-T09](P10/P09-T09.json) | R2_13.03, R5_1.07, R6_1.02, F03 | 3/3 | PASS |
| [P09-T10](P10/P09-T10.json) | R2_13.01, R5_1.09, R6_2.01, F05, X05 | 2/2 | PASS |
| [P09-T11](P10/P09-T11.json) | R2_13.02, R6_1.03, R6_3.02 | 2/2 | PASS |
| [P09-T12](P10/P09-T12.json) | R6_1.03, R6_3.02, F03 | 1/1 | PASS |
| [P09-T13](P10/P09-T13.json) | R2_13.01 | 2/2 | PASS |
| [P10-T01](P10/P10-T01.json) | R6_2.01, R6_2.02 | 5/5 | PASS |
| [P10-T02](P10/P10-T02.json) | R6_2.01, R6_3.02 | 3/3 | PASS |
| [P10-T03](P10/P10-T03.json) | R6_2.03, R6_3.02 | 2/2 | PASS |
| [P10-T04](P10/P10-T04.json) | R6_2.02, R6_4.01 | 2/2 | PASS |
| [P10-T05](P10/P10-T05.json) | R6_4.02 | 2/2 | PASS |
| [P10-T06](P10/P10-T06.json) | R6_5.01, F06 | 2/2 | PASS |
| [P10-T07](P10/P10-T07.json) | R6_4.01, R6_5.03 | 8/8 | PASS |
| [P10-T08](P10/P10-T08.json) | R6_2.02, R6_4.01, X05 | 7/7 | PASS |
| [P10-T09](P10/P10-T09.json) | R6_4.02, R6_5.01, K04, F06 | 3/3 | PASS |
| [P10-T10](P10/P10-T10.json) | R6_5.01, F06 | 2/2 | PASS |
| [P10-T11](P10/P10-T11.json) | R6_2.03, F05 | 1/1 | PASS |

See the [local shadow-advice walkthrough](../docs/operations/P10-Local-Shadow-Advice.md)
and [snapshot publication and rollback](../docs/operations/P10-Snapshot.md).
L1–L3, neural training, real-provider effects and production transport remain disabled.
