# Buddy workflow audit repairs · 18 December 2026

This is follow-up evidence for the six-reviewer project evaluation. The checkout stays at Git
`1ab1b25` plus local changes. No live integrations, deploy, push, or persistent demo migration
were made. This report does not advance P13 or imply production acceptance.

| Evaluation finding | Local repair and direct evidence |
| --- | --- |
| Unsupported goal drafts could be frozen and queued | The current server checks the exact owner-scoped, locked draft before it writes a goal, freezes the draft, or enqueues work. An unsupported draft, including Explain or unavailable runtime criteria, remains editable. Both clients use verified project options where available; the server remains authoritative. The disposable isolated pilot opts into its test capabilities explicitly. |
| A planning retry could buy two inferences after a worker interruption | Migration 0021 claims the goal revision and exact input before inference. A matching validated receipt can resume publication without another model call. An uncertain receipt or changed input cannot dispatch the same work again. Real worker restart and synthetic call-count tests passed; no paid call was made. |
| Externally canceled or terminated Temporal run could leave a stuck goal | Migration 0022 adds the two terminal states to the existing exact-run reconciliation rule. It moves the matching goal to owner review, keeps prior evidence, emits one audit event, and never replays work. Both closure cases passed on disposable PostgreSQL and Temporal. |
| Web receipt and session handling | Validates the scoped question and actual answer receipt. Definite identity loss returns to sign-in; ordinary scope and temporary failures are distinct. |
| Mobile approval navigation | Opens and verifies the exact referenced action and receipt with read calls. It neither approves nor revokes an action. Similar actions are labeled distinctly. |
| Client tests could silently fall out of CI | Both packages expose repeatable test commands. Hosted job pins Node, uses locked installs, runs tests and types and builds the web and offline Android bundle. Local checks passed; the new hosted job was not run. |
| Diagnostics looked healthy or idle when unchecked or blocked | Launcher supports explicit required capabilities without changing its default report. Learner one-shot status distinguishes idle from quarantine, checkpoint required or gap; the freshness report says when producer delivery or quarantine is unchecked. Learner authority remains L0. |
| Stale documentation could misstate the draft API | Runtime contract export documents keyed draft POST conflicts and scoped commit options. Historical phase artifacts are unchanged. Two current schema assertions passed. |

Focused tests used disposable stores, Temporal, and fixture providers. Overlapping test groups are
not additive: core planning/budget checks 11, exact reconciliation 4, launcher 11, learner and archive
16, precommit/authorization/pilot 15, P09/P06 compatibility 49, app unit suites 34, API export 2.

## Still open before production

- **Exact P13 candidate:** historical findings are not current scan evidence. No qualifying scan
  of the exact four runtime and support images was run. [Alpine's ARM64 v3.25 package
  index](https://pkgs.alpinelinux.org/package/v3.25/main/aarch64/sqlite-libs) still lists sqlite-libs
  3.54.1-r0. [Temporal CLI v1.11.0](https://github.com/temporalio/cli/releases/tag/v1.11.0) is a
  promising fixture candidate because the upstream notes list a BusyBox fix, but it also changes
  the embedded server. No pin was swapped or advisory waived. Qualify compatible exact pins,
  independently scan them, and run all 152 mandatory checkpoints against the same candidate.
- **Operating policy and deployment:** real identity, step-up and external providers, production
  retention/hold/restore policy, deployed certificates and rotation, signing and key custody
  need separate configuration and evidence. No deletion or production settings were changed.
- **Product and scale:** full runtime validation across unrelated web views, all native paths and iOS,
  full commercial quota windows, distributed/edge capacity, fair relay scheduling, long learner
  archive segmentation and refresh, and a narrow learner diagnostics identity remain separate.
  No production capacity or learner-quality claim follows from the local synthetic tests.

## Rollback boundaries

Keep migration 0021 and its claims after any application rollback; removing an uncertain claim
can repeat model work. Do not use an old worker that sends planning without claims after the new
worker starts, and drain old workers before upgrading a persistent instance under review.
Migration 0022 can restore the previous allowlist without changing existing review states or audit
rows. The new commit checks do not modify old saved drafts or rewrite existing goals. Do not
re-enable unsupported operations to recover a stuck run or draft.

## Integrated regression

Final run used pinned dependencies, a disposable test engine, a synthetic browser fixture,
and the named disposable Android emulator. The checked source fingerprint was unchanged:
`ae499b3f8f131ef474e4cd63057bd315d2835726bf44f57bc2a164766d5dd04d`. It identifies the tested
source, not a release candidate or scan.

| Check | Exit | Result |
| --- | --- | --- |
| `make lint typecheck check-package`, Actionlint, Git diff check | 0 | Passed; 224 Python source files typechecked. |
| `python scripts/run_gates.py regression P11` | 0 | **428 passed**, 75 deselected. Independently checked **128/128 mandatory checkpoint records**, zero failures or skips. |
| `pytest tests/p12 -k 'not android'` | 0 | **13 passed**, native case deliberately selected separately. |
| `pytest tests/p12/test_native.py` | 0 | **1 passed** in 156.30 seconds on the owned emulator: read-back, independent commit/approval/revoke, typed preparation and discard. |
| Focused P13 tests | 0 | **26 passed** (admission index, HTTP/Temporal/Docker/model pressure, launcher, release evidence, defensive boundaries, and continuous synthetic pilot). Not P13 release acceptance. |
| Client tests and checks | 0 | **25 mobile and 9 web tests passed**. Mobile typecheck and web production build passed; focused offline Android bundle also passed. |

No change was made to the running demo or its database, and no code was committed, pushed, or deployed.
