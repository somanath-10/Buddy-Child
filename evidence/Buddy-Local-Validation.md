# Buddy + child-ai local validation · 18 December 2026

This is development fixture evidence, not a release seal. Use the [local startup and
sign-in guide](../docs/operations/P12-Local-Signal-Desk.md) to reproduce it.

| What I want to do | What was verified | What this does not prove |
| --- | --- | --- |
| Open the app on this Mac | Real web preview and API returned 200 on loopback ports 4173 and 8021; only the edge published a container port. PostgreSQL, Temporal, notifier, learning feed and advice stayed on the fixture networks. Local database migrations succeeded. The preview was restored after disconnect without recreating the databases. | Loopback is not a production security perimeter or a guarantee of blocked outbound traffic. |
| Finish a demo goal | In Chromium, signed in to the synthetic project, created a draft without starting work, confirmed commit, followed the real owner-question notification and answered it. In a separate step, verified the action was synthetic, approved the exact preview, observed a successful receipt, and saw the goal reach COMPLETED. Signed out and returned to the token prompt. | No real Git, model provider, notifications or speech integrations were exercised. |
| Check learner delivery | The separate P13 continuous synthetic workflow test verified exact fake branch and pull-request receipts and artifact evidence, then real child-ai pull and delivery acknowledgment. The ordinary running stack starts unseeded and does not auto-enroll the demo project. | No real training or release of a learner version. Shadow advice is diagnostic only. |
| Keep fixture passwords stable | Fresh startup creates 22 local-only settings in an owner-only `.env` outside Git. The launcher keeps an existing `local.env` without rotating it. With actual named volumes present, a test using only copied nonsecret state and a missing dotenv refused startup and wrote no replacement. Ten focused launcher tests also exercised missing, malformed, truncated, duplicate and legacy files. | This is not production secret management. Keep the original file with the fixture data. |
| Validate Android without a device | TypeScript, six Node tests and a fresh offline Android Hermes bundle passed (585 modules). | No new Android emulator run; available space was below the emulator guard even before boot. No iOS or personal device was tested. |

## Test receipts

- `make lint typecheck check-package` and actionlint passed.
- The earlier interrupted run wrote no final results. The resumed isolated P08 test
  `test_preexisting_foreign_branch_is_never_repointed` passed.
- P12 browser, API and notifications: **11 passed**, native Android case deselected.
- P13 continuous local workflow and then-current launcher checks: **3 passed**.
  The final launcher credential fixes separately passed all **10** selected focused tests.
- P00–P11 portable regression: **400 passed**, 62 deselected (outside this selection);
  **128/128 mandatory checkpoints PASS**, no failures or skips, exit 0 in 539.66 seconds.
- P13 exact-image scan and complete release seal: **blocked**. No deployment and no P14.

See the [production-hardening report](Buddy-Production-Hardening-GATE.md) for the
separate release requirements and [repository cleanup](Buddy-Repository-Cleanup.md) for
historical evidence. Test credentials and live secret values are not included here.

## Post-cleanup rerun

Removed the unused mobile workflow client wrapper, unused web state and styles, and
the duplicate scoped owner-goal lookup. The server route, authorization checks and
transaction behavior are unchanged. The seven focused PostgreSQL route tests passed.

The first full portable run passed 399 tests but failed the Docker sandbox resource
check. The isolated P06-T05 retry passed all 10 tests without changing limits or code.
The second full regression on the same source passed **400 tests and all 128 mandatory
checkpoints**, with no failures or skips. The first failure remains part of the record.

The 11 non-Android P12 tests, nine selected local P13 workflow and launcher tests, web
production build, six mobile Node tests and offline Android bundle also passed. The
Android emulator and exact-image release approval were not part of this rerun. The
credential files, screenshots, and raw local outputs are not included in the Git push.
