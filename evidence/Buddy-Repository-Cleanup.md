# Buddy repository cleanup and issue-fix pass

17 December 2026. This is local software verification, not release approval.

## Fixes

| Area | Problem and change | Verification |
|---|---|---|
| Web session and scope | An old project response could outlive sign-out; goal subpanels could request data before the scoped goal was confirmed. Sign-out now invalidates that browser transport, project paging belongs to the current signed-in view, and subpanels wait for the authoritative goal. | Real Chromium/IPv4 loopback/PostgreSQL flow covers held requests, new owner sign-in, and the single scoped read for an unavailable goal. |
| Android session | A current foreground 401 could leave private state on screen. Cold-start restore discarded a saved token on an offline error. Current unauthorized sessions now clear with a storage-operation fence; offline restore keeps the token and offers retry without revealing old data. A stale response or a rejected different typed token does not clear the saved session. | TypeScript, six deterministic tests, and an offline Android Hermes bundle passed. No new emulator/iOS pass is claimed. |
| Notifications | Losing the reply after the durable receipt was written incorrectly reported an outage and scheduled another attempt. Additive migration 0018 gives that verified receipt priority while retaining fence, lease and missing-receipt refusal. | Actual P12-T06 passed 3/3 on disposable PostgreSQL. |
| Container build inputs | The source/migration allowlist could send local metadata and credential-shaped files into the builder. Explicit later deny rules keep those inputs out. | A real offline scratch-image test failed before the rule change and passed after it; legitimate source and migrations were retained. P00-T06 passed 2/2. |
| Release evidence | An invalid or legacy report could be rejected too late, and a diagnostic could target a prepared evidence directory. Preflight now rejects missing, stale, blocked or mismatched reports before consuming a candidate. Protected evidence paths, exact final-image scan binding, one release-run ID, and the exact Android observation are enforced. | Eight focused tests passed. The actual release CLI rejected the archived report before running a test or writing a snapshot. |

## Checkout organization

The [README](../README.md) and [developer map](../START_HERE_V2.md) now distinguish
current commands, architecture and phase specifications, historical inputs, and test
evidence. The build and deployment instructions keep their stable paths. The historical
source diagram and reports remain linked; they are not extra copies of the active
implementation. No source, migrations, lockfiles, tests, fixtures, or release evidence
were removed. Installed dependencies and the compiled web preview were retained.

## Validation and release boundary

Preflight lint, formatting, typing, package/schema checks, CI workflow lint, and the
web build passed. The P12 browser/API/notification suite passed **11 tests** with the
Android emulator case intentionally excluded. Six mobile tests and the Android bundle
passed separately. These scoped runs do not stand in for a complete native or release run.

P13 stays blocked: a new independent scan must cover an exact prepared candidate and
the supporting services. The signed stable ARM64 Alpine SQLite fix was still not published
in the candidate channel checked; no Python, PostgreSQL, Temporal, or sandbox repin
was adopted without exact scan and runtime/restore proof. See
[image hardening evidence](P13-IMAGE-HARDENING.md). No deploy, live integration,
or P14 work was started.

## Final cleanup and portable regression

- Removed from the checkout: **14 ignored macOS metadata files** and **364 generated cache files** in 65 cache directories (41.2 MiB of cache data). They were moved outside the checkout rather than permanently erased. The installed dependencies and web build used by the local preview are still present. No tracked files were removed.
- P00–P11: **128/128 mandatory checkpoints passed** on unchanged release inputs `72ee1ccc326a47dc622a5c662f8901469d84257c3fc9ea4c9957a7a40642ccad`. Pytest: 398 passed, 61 deselected in 433.20s (0:07:13)
- The outer shell wrapper hit a reserved variable name after pytest and the checkpoint
  runner finished. All 128 saved checkpoint records were independently checked for PASS,
  zero failures, zero skips, and pytest exit 0. The source fingerprint still matched.
