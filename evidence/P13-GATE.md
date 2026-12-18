# P13 local release gate

**17 December 2026 | BLOCKED | Do not advance to P14 or deploy.**

Full P00–P13 cumulative run on the local synthetic stack: **1 FAIL, 151 PASS** across 152 mandatory checkpoints.
P00–P12 contributed 140/140 passes; P13 contributed 11/12. Test runner: 1 failed, 432 passed, 11 deselected in 695.74s (0:11:35).
Supplementary: 11 passed, 433 deselected in 1.40s. No other mandatory checkpoint failed.

The first full run exposed an unstable recovery assertion: protobuf maps emitted matching
metadata in a different order on restore. The final test compares deterministic bytes per event,
while still checking all fields, metadata values and event order. Both the focused restore and
the cumulative rerun passed recovery after the correction.

Release-input SHA-256: 2609637163b022b491083124faff8f7ea61f9410d18d5a75b1dd827c10a5536c. Unchanged throughout the run.
All [per-check JSON files](P13/) preserve the original nonzero gate outcome. No release seal, public
deployment, live speech/push/provider, production telemetry, commits or pushes were made.

## Release security

The [current scan report](P13-SECURITY-SCAN-CURRENT.json) binds the current Python, web, and mobile locks, the three
exact local runtime inventories, the Compose pins, and a fresh verified advisory database.
The final Python and browser locks contain zero high/critical findings. Three targeted mobile
dependency updates cleared the high findings: the current mobile lock has zero high/critical and
seven medium. The hardened TLS and scope checks are necessary but do not override the image scan.

| Scanned image | Critical | High |
|---|---:|---:|
| Buddy edge | 1 | 73 |
| Buddy foundation | 5 | 105 |
| Buddy learner | 5 | 105 |
| Fixture database | 4 | 136 |
| Fixture temporal | 0 | 10 |

Totals count package/advisory pairs per image, not unique vulnerabilities across the stack or
confirmed exploitability. In particular, the official Debian review notes that the flagged zlib
MiniZip component is not built in Bookworm. That clarification is not a blanket waiver.
P13-T01 deliberately failed on the first image with unresolved severe findings. Four official
pinned replacement comparisons still contained severe findings, and none was adopted. Follow-up:
build candidate images from maintained patched bases, retest PostgreSQL/Temporal compatibility,
scan the exact rebuilt inventories, and rerun the cumulative release gate before piloting.

## Functional and visual evidence

- The [recovery drill](P13/P13-T09.json) tested a local PostgreSQL base backup plus WAL cut, Temporal
  histories and authenticated resume, TLS MinIO ciphertext, retained receipts, isolated learner replay
  and one exact fake-action attempt without redispatch. See [rollback/recovery checks](P13/P13-T10.json).
- The [capacity runbook](../docs/operations/P13-Local-Capacity.md) covers a 50-workflow local cap,
  bounded overflow and independent contention. This is not 50 concurrent sandboxes, 10,000 users,
  production capacity, or a multi-node availability result.
- [Fleet Signal](../docs/operations/P13-Fleet-Signal.md) has signal and rule tests. No continuous
  scraper was started; the Grafana UI was not rendered.
- The [P12 console report](P12-GATE.md) documents prior Chromium and Android 37 fixture passes.
  A previous P13 rerun rejected local Android sign-in. Isolating Metro's cold cache exposed a second
  concrete blocker: Expo 54's pinned Metro used the removed image-size filepath overload for
  development assets. The checked-in postinstall patch uses the maintained v2 file API; the mobile
  security update was not reversed. A clean offline npm install and 583-module Android Hermes export
  succeeded. [Two independent cold-cache emulator runs](P13-ANDROID-CLEAN/README.md) exercised
  exact sign-in, editable voice
  read-back, explicit commit, separate approval/revocation and no executor effect.
  iOS, physical mobile hardware, real speech and real push were not tested.
  Eight cumulative-run screenshots are retained locally.
- Preflight output confirmed Ruff, strict mypy, package/lock validation, and browser/mobile builds.
- See [local fixture review](../docs/operations/P13-Local-Release-Candidate.md) for the restricted demo
  and the [release evidence runbook](../docs/operations/P13-Local-Release.md) for sign-off boundaries.

## Final-phase checkpoints

| Checkpoint | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P13-T01](P13/P13-T01.json) | R1_3.01, R1_4.03, R5_2.01, R7_2.01 | 2/3 | FAIL |
| [P13-T02](P13/P13-T02.json) | R2_3.04, R7_1.01, R7_2.01 | 5/5 | PASS |
| [P13-T03](P13/P13-T03.json) | R2_8.05, R7_2.02 | 11/11 | PASS |
| [P13-T04](P13/P13-T04.json) | R7_1.01, R7_4.01 | 4/4 | PASS |
| [P13-T05](P13/P13-T05.json) | R7_5.01, R7_5.02 | 1/1 | PASS |
| [P13-T06](P13/P13-T06.json) | R7_3.01, R7_4.01 | 4/4 | PASS |
| [P13-T07](P13/P13-T07.json) | R7_3.01 | 1/1 | PASS |
| [P13-T08](P13/P13-T08.json) | R1_3.02, R2_12.04, R5_1.01, R6_5.03, K01, F04 | 4/4 | PASS |
| [P13-T09](P13/P13-T09.json) | R5_3.01, R7_5.01, F14 | 1/1 | PASS |
| [P13-T10](P13/P13-T10.json) | R7_5.01, R7_5.02, K05, F03 | 1/1 | PASS |
| [P13-T11](P13/P13-T11.json) | R2_5.03, R7_1.01, R7_4.01, X01 | 3/3 | PASS |
| [P13-T12](P13/P13-T12.json) | R2_7.06, R4_5.01, R6_5.02, R6_6.01, R7_3.01, K06, X05 | 2/2 | PASS |
