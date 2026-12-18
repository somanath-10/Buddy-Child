# Buddy + child-ai assurance pass

17 December 2026. Working-tree release-input SHA-256: **aeeb4556eb755d9ba00ec6a9c2e777b8b8210d67bd759c53fa1b5b43f1f32963**.
The source was unchanged throughout the cumulative run. This is a local fixture review,
not an owner acceptance, public deployment, production readiness statement or P14 start.

## Evidence run

- **148/152 mandatory checkpoints passed.** 2 failed, 432 passed, 14 deselected in 683.38s (0:11:23).  Other nonpassing checkpoints: P12-T03, P12-T04, P12-T07.
- Supplementary workflows: 14 passed, 434 deselected in 3.74s.
- Preflight, cumulative run, and supplementary exits: `PREFLIGHT_RC=0`, `REGRESSION_RC=1`, `SUPPLEMENTARY_RC=0`.
- All sanitized checkpoint results: [gates](Buddy-Assurance/gates/). Screenshots are retained locally. The focused Android run passed on the polished app. The cumulative run did not pass Android: the existing segmented keyboard driver submitted a different bearer, which the app correctly rejected. This single test maps to three mandatory checkpoints. A repeat attempt also hit the host free-space guard before app setup.
- Read the [feature and design map](../docs/operations/Buddy-Feature-Coverage.md) for
  phase-by-phase scope, source, simulated dependencies, and unrun/deferred work.
  The earlier [P13 report](P13-GATE.md) remains historical evidence, not overwritten.

## Changes and verification

| Area | Change and evidence |
|---|---|
| Web visual design | Editorial Signal Desk typography, circuit detail, distinct owner questions and exact approvals, readable evidence dossiers, responsive 320/390 layouts, keyboard focus, reduced motion. |
| Web workflow and state | Real Chromium follows a direct ambiguous draft into clarification, races two ordinary owner edits with server rollback of the stale edit, checks tab-memory-only sign-in, and verifies a READ acknowledgement does not answer a question. Keyboard focus moves to the acknowledgment only if still held by the activated action. The notification DTO now matches the actual phone-push wire value. |
| Artifacts | Preview bytes remain bound to current project/identity, artifact ID, revision and digest; unavailable, changing or failed metadata hides the prior preview. Normal verified text and artifact workflows were rerun locally. |
| Native design | Compact branded header, clearer goal status and protected-review/receipt hierarchy, focus feedback and reduced-motion cancellation. Preserves editable simulated voice read-back, explicit commit, and separate manual exact-action approval/revoke. |
| Learner and workflows | Existing verified experience, protected fake effects, bounded local pressure, recovery, L0-only advice, negative authority cases and fail-closed state are covered by the cumulative gates. |
| Budget continuity | Three new supplementary cases verify normal cancellation releases capacity without refunding unknown scope spend; timed-out primary cannot trigger a fallback with insufficient budget; a local settlement rollback does not duplicate the call or return an uncharged success. |
| Release integrity | A successful future T01 must report the exact attestation and per-image identifiers; the seal now refuses missing, changed or unrelated image evidence compared with T06, rather than trusting two independent pass labels. |

## What remains

1. **P13-T01 is blocked.** The [current scan](P13-SECURITY-SCAN-CURRENT.json) still
   reports serious findings on previously captured exact runtime images, starting
   with the edge. Those IDs are not the unscanned final regression build. Before a
   release, build one immutable candidate, scan its exact snapshots (include the
   sandbox runner), bind the same snapshots into T06, and rescan supporting DB/Temporal.
   The current make shortcut does not create this frozen same-image chain by itself.
   Additional official arm64 comparisons did not provide a clean replacement: Python Alpine
   still has an unresolved SQLite advisory; PostgreSQL Alpine's operating-system packages
   scanned clear for severe findings but its bundled gosu still did not; production Temporal
   also retained severe findings and is not a drop-in replacement for its dev fixture.
2. **Interrupted model settlement can strand capacity.** Reviewed code can retain an
   abandoned pending reservation indefinitely after process or settlement loss. No
   supported operator reconciler exists. The safe follow-up is a bounded recovery
   design that preserves unknown per-scope spend, releases confirmed abandoned capacity,
   and never retries a provider effect without evidence.
3. **Do not treat simulations as production.** Real identity providers, speech, push,
   external Git operations, iOS or physical devices, sustained load, multi-node
   operations and P14 were not exercised or authorized. No live side effects or
   deployment occurred.

## Follow-up: all P12 interface checkpoints passed

After the cumulative run, the Android test driver was changed to enter the exact
synthetic token using the Android accessibility test API, without changing app sign-in
or relaxing verification. The harness rejects stale layout dumps and verifies that
the local gateway received precisely the test's expected bearer. Two independent
clean Metro regressions passed in 72.13 s and 72.77 s. The complete phase rerun then
passed **12/12 P12 checkpoints**, 10 distinct tests in 111.80 seconds, with no skips.
This separately clears the three P12 test-driver failures from the earlier run; it is
not a new P00–P13 cumulative run or a P13 release pass.

Current release-input SHA-256 for this P12 rerun: `4cd14833c93aaffd5321ec7989893b83043c160d4527f7522ec20dba2058e100` (unchanged before and after).
See [checkpoint records](Buddy-Assurance/p12-recheck/). The newer browser and Android screenshots are retained locally.

## Nonpassing checkpoints in the earlier cumulative run

- [P12-T03](Buddy-Assurance/gates/P12-T03.json): FAIL (0/1 individual checks passed).
- [P12-T04](Buddy-Assurance/gates/P12-T04.json): FAIL (1/2 individual checks passed).
- [P12-T07](Buddy-Assurance/gates/P12-T07.json): FAIL (2/3 individual checks passed).
- [P13-T01](Buddy-Assurance/gates/P13-T01.json): FAIL (2/3 individual checks passed).
