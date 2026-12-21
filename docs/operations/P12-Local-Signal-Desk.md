# P12: Run Signal Desk locally

Signal Desk is the fixture owner console for Buddy. It uses scoped, verified server state and
keeps owner questions, action approvals, and execution receipts visibly separate. It does
not publish to GitHub, send real notifications, use live speech, or change the learn-only
shadow model.

## Start Buddy + child-ai locally

From the Buddy checkout, point Docker at a local engine. If you use the dedicated Buddy
Colima profile, use the example below. The launcher does not change your default Docker
context. It assigns an isolated project name; only the API and console bind to loopback.

~~~sh
export DOCKER_HOST="unix://$HOME/.colima/buddy-phase-tests/docker.sock"
# Keep Docker Desktop's context and credential helper out of this local fixture.
export DOCKER_CONFIG="$HOME/.local/state/buddy-child-ai/docker-client"
(umask 077; mkdir -p "$DOCKER_CONFIG")
unset DOCKER_CONTEXT
test -S "${DOCKER_HOST#unix://}"
docker --host "$DOCKER_HOST" info --format 'Engine: {{.Name}} ({{.ServerVersion}})'
# Confirm the engine name is colima-buddy-phase-tests before continuing.
python3 scripts/signal_desk_local.py up
(cd apps/web-console && npm ci && npm run build)  # first install or dependency change
python3 scripts/signal_desk_local.py preview
~~~

Open **http://127.0.0.1:4173** on that Mac. In another terminal with the same Docker
settings, run `python3 scripts/signal_desk_local.py token` and paste the short-lived local
owner token into Signal Desk. Do not copy it into chat or commit it. The browser keeps the
bearer in memory; the signing key and service credentials stay on the server.

The launcher generates the persistent fixture credentials into the owner-only
`~/.local/state/buddy-child-ai/signal-desk/.env`. Existing setups using `local.env` keep
that path and their passwords. If the file is missing or damaged and the named database
volumes still exist, restore the original private file. Do not substitute `.env.example`
or create new passwords for these volumes. There are no OpenAI, GitHub, email, push or
speech keys to supply for this setup.
PostgreSQL and Temporal are real local services using synthetic data. The model, Git
effects, notification delivery and speech are fixtures, not live integrations. Buddy and
child-ai use separate database identities. An unseeded learner does not enroll projects
automatically, so no learned recommendation is expected. For synthetic enrollment, pull,
ACK and replay evidence, run the P09 gates in the [learner walkthrough](P09-Local-Verified-Experience.md).
Shadow advice cannot choose or execute actions.

Use `python3 scripts/signal_desk_local.py status` to check the containers, or
`python3 scripts/signal_desk_local.py stop` to stop them without deleting data.
Stop the preview with Ctrl+C in its terminal. To set different loopback ports for a new
fixture, pass `--api-port` and `--web-port` to `up` with a new private `--state-dir`; reuse
that state directory for later commands. An occupied preview port fails rather than
silently changing the origin.

## What is ready right now?

Run `python3 scripts/signal_desk_local.py readiness` with the same Docker settings
and private state directory as `up`. It reads the named Compose project's most recent
healthcheck results and prints JSON. It doesn't start services, generate tokens, query
owner data or run a workflow.

- **Edge liveness** reports the edge's HTTP liveness check. **Gateway DB readiness**
  combines the API's database check with PostgreSQL's own readiness check. Neither proves that goals can be processed.
- **Goal orchestration** combines API, database, Temporal, relay and workflow worker checks,
  including the worker's check for task-queue pollers. **Fake execution** also requires
  the fixture executor check. These are dependency checks, not delivery receipts.
- **Learning pull**, **shadow observation** and **fake notifications** are independent.
  A running child pull or advice process has no healthcheck, so its capability is
  `unchecked`, not healthy. For a verified learner round trip use the P09 gates.

Each service shows its process state separately from its last healthcheck.
`checks_passed` means all listed dependencies were running with healthy checks;
`degraded` means a service was absent, not running or unhealthy; `unchecked` means
evidence was inconclusive (for example, a check is still starting). An empty project
is not healthy. Exit 0 means a snapshot was obtained, **not** that all checks passed;
an unavailable inventory exits 2. Inspect `capability_checks` for each result.
For an automated dependency check, pass a repeatable `--require-capability` flag,
for example `readiness --require-capability gateway_db_readiness --require-capability goal_orchestration`.
The same JSON is emitted; exit 1 means at least one named check was degraded or
unchecked, and exit 2 still means the inventory could not be observed.
Other capabilities do not affect the strict check.
No probe measures queue lag or runs an owner-to-receipt or learner transaction;
`end_to_end` stays `not_run`. Use the walkthrough and phase gates for those claims.

## Exercise the owner flows

1. Sign in, switch to an allowed project, and inspect inbox provenance. Treat source text as
   untrusted even when it came from a signed test ingress. Accept or dismiss a suggestion;
   acceptance creates a draft, not a goal.
2. Edit the draft and commit it explicitly. Watch the task timeline and current workflow
   summary. Trigger an owner question and answer only in the question card. That is not action
   approval, and a new approval still needs its own action preview.
3. Inspect the exact action hash, target, scope, expiry and risks. Decline a simulated action,
   or separately confirm a fresh exact approval in the fake demo. Simulate expiry, a stale
   review. Never infer a completed or rolled-back state from a partial or uncertain receipt.
   For a completion/reconnect check, use a synthetic `demo` review. Once the server shows a
   completed goal, open **Verification** and confirm its evidence. Record the goal ID and
   verified result before signing out or refreshing. Sign in again and open that same ID;
   confirm the result persisted without committing a second goal. See the [recorded P12
   fixture evidence](../../evidence/P12-GATE.md).
4. Open Notifications, mark a normalized reference as read, and revisit the authenticated
   goal. A notification link or read acknowledgement has no execution authority.
5. In web **Goals**, use **Find a goal** to filter the current page, or use **Open exact ID**
   with a full goal ID in the selected project. Searching cannot create or change a goal.
6. In the mobile app, select **Type a request** or choose a simulated transcript. Review or edit
   the words, select **Prepare draft only**, then choose **Commit goal explicitly** only when
   ready. A spoken or transcribed approval is never accepted. Use a disposable Android emulator,
   not a personal phone. Do not opt into live audio or push.
7. In **Goals**, filter the current page by repository target, status or goal ID.
   Use **Next page** or **Previous page** to browse. Copy the goal ID from the details
   screen, then use **Open exact ID** to return to that goal in the same project.
   A goal ID is a reference, not access; Buddy still checks owner and project scope.

For the Android fixture, use a disposable AVD named `BuddyP12Fixture` with Expo Go
for SDK 54 and the paired local API. Never point the scripts at a personal device. The
native gate starts a fresh local API and Metro session on the selected emulator and tests
real server writes rather than a mock. It builds a disposable Android accessibility
instrumentation helper (JDK 17, Android platform 36 and build-tools 36.0.0); the helper
sets the exact synthetic token in the visible secure field, then is removed. It does not
create a session or bypass normal sign-in. The API test verifies exact header equality
without printing the token. No personal handset or real credential is supported:

~~~sh
(cd apps/mobile-app && npm ci && npm run typecheck)
export BUDDY_NATIVE_ADB_SERIAL=emulator-5586  # replace with the owned fixture's actual serial
export BUDDY_NATIVE_EVIDENCE=/tmp/buddy-native-screenshots
mkdir -p "$BUDDY_NATIVE_EVIDENCE"
python scripts/run_gates.py regression P12
~~~

The fixture tests do not require Apple Simulator, a personal phone, or live audio.
iOS compatibility is not verified by the Android gate.

The [P12 OpenAPI snapshot](P12-OpenAPI.json) is historical. Export the current scoped
fixture API from the installed checkout with `uv run --locked python -m buddy.gateway.openapi`.
This prints the schema without opening a port or connecting to a database. For example,
the two current draft POSTs document the optional `Idempotency-Key` header and HTTP 409;
the historical snapshot predates those changes.

For acceptance, exercise these flows at both desktop and narrow phone widths, via keyboard, in reduced
motion, and on the native Android fixture; use an explicit limitation entry if a platform
could not be tested.
