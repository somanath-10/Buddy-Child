# P06 isolated synthetic runtime gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P05 passed. Tested local working tree on base `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`457419595703ae5177fad1446c85878d80299cfb1ce5a8c3492fd5e3f4ffd0fd`. No Git commit/push, deployment, live provider, real repository, or protected
external action.

## Scope and implementation

P06 adds one explicitly selected, bounded, synthetic optimization fixture, not a general shell.
The trusted local launcher admits only the sealed fixture image and fixed operation identifiers.
The isolated runner gains no host mounts, Docker socket, database identity, provider credentials,
or network access. The Builder writes only its synthetic scratch area; the Reviewer is physically
read-only and has no Builder tool. Their distinct hosted model profiles are deterministic fakes.

Typed, immutable runtime specs pin the role, attempt/fence, exact approved image, input, strategy,
limits and current scope. Tasks remains sole writer; independent verification checks exact hashes
and baseline/post exit status. A stale, forged or failed runner report never becomes a verified
result. The offline package/tool catalog verifies exact project, coordinate, metadata and artifact
hash with no installation, activation, URL fetch or executable content.

Changed areas include `src/agent_runtime/`, `src/fixture_launcher/`, shared fixture contracts,
closed registry/planner/model routes, bounded offline catalogs, runtime-aware Tasks and
Verification/Workflow composition, `0007_runtime_evidence`, the sealed image and role-specific
gates. Prior P04/P05 fixture behavior and archived replay are preserved. The offline wheel check
verified all six namespaces and excluded local credential files.

## Executed verification

Mac ARM64 and Linux/Colima Docker 29.5.2, cgroup v2, effective default seccomp,
actual separate synthetic worker, real disposable Temporal and PostgreSQL. The Docker sandbox is
nonroot, read-only, no-new-privileges, all capabilities dropped, CPU/memory/PID/output/deadline
bounded. Tests verified only loopback and no external routes or engine-published ports by actual
configuration and kernel inspection, **without sending any probing traffic**.

| Check | Observed |
|---|---|
| Ruff lint/format, strict mypy, dependency lock, Git whitespace | Exit 0 |
| Package contracts and fixture checks | Exit 0 |
| `python scripts/run_gates.py regression P06 --output-dir <temporary>` | Exit 0; 234 gate tests passed in 242.37 s across all 74 mandatory checkpoints. All 11 supplementary tests passed separately, for 245 distinct tests total. |

| Gate | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P06/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P06/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P06/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P06/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P06/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P06/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P06/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P06/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P06/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P06/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P06/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P06/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P06/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P06/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P06/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P06/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P06/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P06/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P06/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P06/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P06/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P06/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P06/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P06/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P06/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P06/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P06/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P06/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P06/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P06/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P06/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P06/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P06/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P06/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P06/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P06/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P06/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P06/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P06/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P06/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P06/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P06/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P06/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P06/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P06/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P06/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P06/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P06/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P06/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P06/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P06/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P06/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |
| [P05-T01](P06/P05-T01.json) | R2_11.02, R5_1.05, R7_2.02 | 9/9 | PASS |
| [P05-T02](P06/P05-T02.json) | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 | 5/5 | PASS |
| [P05-T03](P06/P05-T03.json) | R2_11.03, R2_12.01 | 11/11 | PASS |
| [P05-T04](P06/P05-T04.json) | R2_12.02, R5_1.06 | 4/4 | PASS |
| [P05-T05](P06/P05-T05.json) | R2_6.07, R2_12.03, K05 | 5/5 | PASS |
| [P05-T06](P06/P05-T06.json) | R2_6.07, R2_12.03 | 8/8 | PASS |
| [P05-T07](P06/P05-T07.json) | R2_12.04, R5_2.01, K03 | 9/9 | PASS |
| [P05-T08](P06/P05-T08.json) | R2_8.04, R2_11.02, R2_12.01, K03, F07 | 5/5 | PASS |
| [P05-T09](P06/P05-T09.json) | R2_11.01, R2_12.02, R5_1.06, F07, F14 | 13/13 | PASS |
| [P05-T10](P06/P05-T10.json) | R2_12.03, R7_2.02, F07 | 8/8 | PASS |
| [P05-T11](P06/P05-T11.json) | R2_6.07, X01 | 3/3 | PASS |
| [P05-T12](P06/P05-T12.json) | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 | 12/12 | PASS |
| [P06-T01](P06/P06-T01.json) | R2_6.06, R2_7.05, R3_1.03, R3_2.01, R5_3.02 | 4/4 | PASS |
| [P06-T02](P06/P06-T02.json) | R2_7.02, R2_7.05, R3_2.01 | 5/5 | PASS |
| [P06-T03](P06/P06-T03.json) | R3_1.03, R3_2.01 | 5/5 | PASS |
| [P06-T04](P06/P06-T04.json) | R3_2.02, R3_3.01, R4_4.02 | 4/4 | PASS |
| [P06-T05](P06/P06-T05.json) | R2_7.04, R2_8.02, R3_1.01, R3_1.02, R3_1.03, R3_2.03, R3_2.04 | 10/10 | PASS |
| [P06-T06](P06/P06-T06.json) | ENG-P06-T06 | 10/10 | PASS |
| [P06-T07](P06/P06-T07.json) | R3_3.01, R4_4.01, F13 | 2/2 | PASS |
| [P06-T08](P06/P06-T08.json) | R3_3.02, R4_4.02, F13 | 7/7 | PASS |
| [P06-T09](P06/P06-T09.json) | R2_7.03, R2_8.02, R3_1.01, R3_2.04, R5_1.01, R5_1.03, F04, F05 | 25/25 | PASS |
| [P06-T10](P06/P06-T10.json) | R2_6.04, R2_7.02, R2_10.01, F11 | 6/6 | PASS |

## Evidence and limits

The local workflow fixture ran the two roles separately and independently reran their exact
work. The baseline/post checks moved from exit 1 to exit 0 for the sealed synthetic patch.
A failed independent check did not pass; cancel joined fixture container cleanup. The actual
worker process was stopped mid-fixture, and the same run resumed only after the older fence
was cleaned and a fresh attempt admitted; late/fabricated reports were denied. This does not
demonstrate containment of arbitrary hostile code or production multi-tenant isolation.
The standard fixture does not fetch third-party dependencies. See the [local fixture
walkthrough](../docs/operations/P06-Local-Sandbox.md).

There is no supported direct sandbox launch API or default Compose engine access. Stop or clean
up only the owned sandbox fixture resources. Runtime evidence is append-only; preserve it and
the Temporal/DB history in any reviewed rollback.
