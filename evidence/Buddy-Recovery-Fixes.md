# Recovery and reliability fixes

Change report, 22 December 2026, on top of commit `4cbf048`. **This is not a gate report.**
No phase status or owner acceptance changed, and P13 stays BLOCKED.

## What changed

| Area | Change |
|---|---|
| Workflow recovery (migration 0023) | Outages delay start commands, task deliveries, planning and finalization instead of ending the goal. An externally ended run closes its open work |
| Executor | Asks again only when no send was admitted. Unreachable reads are not counted. A read-only loop settles unresolved effects after a goal ends |
| Notifications | Three tries over about ten minutes instead of failing quickly |
| Owner data (0024) | Newest-first lists, renewable suggestions, hourly erasure of expired inbox text |
| Learning (0025, learner 0005) | Independently confirmed failing checks reach the learner, feed history check, operator commands, release bound to a dataset that rebuilds the model |
| Gateway | Database failures return a retryable or generic error and are logged without content. Optional trusted proxy setting, off by default |
| Web and mobile | Correct empty and error states, automatic goal refresh, revoke stays available when a receipt cannot be read, keyboard focus, safer retry keys |
| Owner release and erasure (0026) | The owner can free a stuck target without claiming an outcome, and can erase test conversations on request |
| Monitoring and CI | Alert for stopped relay commands. CI no longer runs twice for a pull request. Informational dependency audit |

## Follow-up review of commit `41dfedc`

Two independent reviews, one for security and one for reliability, found no critical or high
defect and no route to a second send. These smaller defects were fixed, each with a test:

| Severity | Defect | Fix |
|---|---|---|
| Medium | An effect whose provider never answers stayed `UNKNOWN`, so the owner could not release it | Moves to `MANUAL_REVIEW` an hour after the attempt started, once the goal has ended |
| Low | A release went ahead when the last proof read got no answer | Waits up to 30 minutes for an answer |
| Low | The erase command skipped rows in use and still reported success | Counts again and fails if text remains |
| Low | Text added to an erased draft could never be erased (0027) | The marker is cleared on new text |
| Low | A lost reply to a slow START could still end the goal | The run waits about 19 minutes for its binding |
| Low | Behind a trusted proxy, one IPv6 client could fill the rate-limit table | One bucket per /56 |
| Low | Correcting a memory fact between pages repeated rows | A fact keeps its first position |
| Low | One failing action delayed others in the late check | Errors and back-off are per action |

## Checks on the final tree

Tests ran on a copy of the working tree with real native PostgreSQL and Temporal.

| Check | Result |
|---|---|
| `ruff check`, `ruff format --check` (Makefile scope) | PASS |
| `mypy src` | PASS, 202 files |
| `scripts/check_package.py` | PASS |
| Python tests | 640 collected: **578 passed, 62 could not run here** |
| Web console | 22 tests PASS, type check PASS, production build PASS |
| Mobile app | 33 tests PASS, type check PASS |

The 62 tests that could not run:

| Count | Reason |
|---|---|
| 52 | Need the sandbox image |
| 7 | Need to build a container image |
| 1 | Android device (P12) |
| 1 | Fresh vulnerability scan (P13-T01) |
| 1 | Needs `gitleaks` and `actionlint` |

**Extra evidence, not a gate result.** 45 of the 52 sandbox tests were repeated with an
in-process stand-in for the sandbox image, and 41 passed, including the browser end-to-end
tests. The other four need real containers. The remaining seven test the sandbox itself, so a
stand-in would prove nothing.

Hosted CI passed its portable P00–P11 job, which builds the images, on commit `41dfedc`. The
follow-up fixes above are newer than that run.

## Not run or blocked

| Item | Reason |
|---|---|
| Tests that need the sandbox, storage or browser images | The owner chose no downloads, and the images are not on this computer |
| P13-T01 vulnerability scan | Needs a fresh scan. The recorded scan is stale and image patching is still open |
| Android device test | No device or emulator run |
| `promtool`, `actionlint`, `gitleaks` | Not installed. The alert rules and workflow file were only parsed as YAML |
| Live identity, model and GitHub providers | Outside the approved scope |

## Known issues

- `CONFLICT` and `REJECTED` start commands still need manual handling.
- A GitHub send with no matching receipt keeps its target until the owner releases it. The mobile app does not offer the release.
- The changed sandbox image, including its new wrong-change operation, has not been built. Only its script and launcher arguments were tested. Images built earlier no longer match the source pin.
- Goals already in `REQUIRES_REVIEW` stay closed; the new recovery does not reopen them.
- Conversation text is erased only on request (`--erase-conversations --apply`). On 22 December 2026 the owner had it run on the old local Signal Desk demo database, which was first upgraded to 0026: one message erased. That stack needs matching new images before it can start again.
- The learner is asked about one strategy at a time, so its advice compares nothing yet.
- Memory facts and artifacts are not cleaned up automatically.
- The first start of the `workflow` profile **permanently erases** inbox text that has already expired.

## Rollback

Revert the commit. A database that was not upgraded needs nothing else. After
an upgrade, migrations 0023 to 0027 refuse to downgrade so that evidence is kept. Drain open
workflows and stop the workers before restoring older binaries, because older code cannot
replay the new workflow histories. Stop the `retention` service to pause erasure; erased text
can only come from a backup.
