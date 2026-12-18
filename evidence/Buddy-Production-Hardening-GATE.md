# Buddy + child-ai production hardening follow-up

17 December 2026. **No production launch or P14.** This report records local engineering
results and open release blockers, not owner acceptance or deployment approval.

## Useful daily workflow

- Signal Desk web: find a previous goal on the visible history page by target, status, or
  ID, move between pages, or open a full goal ID within the selected project. This is a
  scoped read, not account-wide search, and cannot issue a decision.
- Android: **Type a request** to prepare a draft without simulating a transcript.
  Review or discard it; only **Commit goal explicitly** starts a goal. Protected decisions
  remain separately confirmed. Older foreground reads no longer update a different
  owner view or override a newer refresh.
- Start with decision triage, draft-to-commit, and evidence review. See the
  [daily workflow and controlled pilot guide](../docs/operations/Buddy-Production-Readiness.md).

## Reliability and release controls

- Model gateway: abandon a stale admission lease on the next request after 120 seconds,
  preserve the worst-case reserved charge, and refuse late results. No replay or refund.
  See the [recovery runbook](../docs/operations/P13-Model-Capacity-Recovery.md).
- Release: freeze the build source and four exact local images (including the sandbox)
  first. A separate scan report must cover that same bundle. A normal test run, older
  scan, renamed image or mismatched sandbox cannot produce a release seal. See the
  [isolated preparation and recreate evidence](P13-RELEASE-WORKFLOW.md).
- Edge: a replacement ARM64 build passed its isolated proxy and TLS smoke and scanned
  with zero high or critical findings. This is about the exact locally scanned image,
  not other platforms or a new candidate. See the
  [image hardening report](P13-IMAGE-HARDENING.md).

## Release boundary

P13 stays blocked until the same prepared bundle has fresh, matched security evidence
for all runtimes, sandbox and supporting services, and every mandatory gate passes
in one unchanged-source run. PostgreSQL and Temporal still have high/critical findings.
The proposed Python Alpine base still has an unresolved ARM64 SQLite finding; it is not
a cleared replacement for the app or sandbox. Readiness for real credentials, live
integrations, production load, a real operator pilot, and iOS has not been established.

## Validation log

- Final preflight: `make lint typecheck check-package`, production web build, mobile
  TypeScript, and two mobile refresh-fence tests passed. The offline Android Hermes export
  also passed. Browser goal finder test separately passed against a scoped gateway and
  PostgreSQL, including pagination, keyboard, 320px layout, and cross-owner denial.
- P12 recheck: **12/12 mandatory checkpoints, 10 tests passed, no skips** (147.65 s).
  Current input SHA-256 `4d512ab7029c295e26fe1d7f95c5aea34b152e7e17c17ffefc6543773e2040b3`
  matched before and after. Real local headless Android validated sign-in, simulated
  voice clarification, explicit goal commit, separate exact approval and revocation,
  and the typed prepare/discard flow without creating a further goal or approval.
  See [checkpoint records](Buddy-Production-Hardening/p12/). Synthetic Android screenshots are retained locally.
- Before that recheck, concurrent diagnostics exhausted free disk space. A P12 attempt
  failed the Android headroom guard and timed out committing a notification receipt.
  The P00–P11 run was interrupted after a P08 failure; it is not a fresh cumulative
  pass. Only the dedicated disposable test storage was reclaimed. The original safety
  guard stayed enabled.
- Official P13 diagnostic on the same unchanged source: **40 passed, 1 failed,
  2 setup errors** (112.07 s). The fault/recovery gate **P13-T03 passed all 18 checks**,
  including all seven new budget/recovery cases. T01 correctly refused the historical
  v1 scan; two checks could not start their disposable Compose stack in this attempt.
  [Initial diagnostic gate records](Buddy-Production-Hardening/p13-initial/).
- Offline, redacted Gitleaks scan of the 491 release-input files (same input SHA as
  above): **0 findings**. This is one part of the required security review, not a new
  image vulnerability report.

### Final standard-Compose rerun

- Unchanged release-input SHA-256: `4d512ab7029c295e26fe1d7f95c5aea34b152e7e17c17ffefc6543773e2040b3`. Earlier P08-T08 failure
  did not recur: **5/5 passed** in the [focused P08 rerun](Buddy-Production-Hardening/p08/).
- P13: **11/12 local checkpoints passed**. Pytest: 1 failed, 42 passed, 412 deselected in 201.43s (0:03:21).
  Nonpassing: P13-T01 FAIL. See the
  [final P13 diagnostic records](Buddy-Production-Hardening/p13/).
- The signed-owner TLS and non-destructive gateway/edge recreate now passed
  with the normal Compose invocation. The Compose edge ID is not the separately
  scanned standalone edge ID. Do not transfer scan results between them.
- This phase-only diagnostic did not execute all P00–P13 tests together and did
  not issue a release seal. No deployment or optional integration was started.
