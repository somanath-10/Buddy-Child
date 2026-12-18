# P10: Local read-only advice in shadow mode

Buddy completes the same plan and protected actions whether the learner is fast, slow,
unavailable, or sending invalid replies. The planner stores the same canonical plan.
After that plan commits, a bounded local queue can send a preselection observation to a
separate worker. No advice goes to the planner, runtime, policy, or approval path.

## Run the fixture

Use the fresh project and private credential-file setup in the
[P09 walkthrough](P09-Local-Verified-Experience.md). Start the optional shadow services
together with the isolated learner and fixture workflow:

~~~sh
BUDDY_DEV_FIXTURES=true BUDDY_SHADOW_OBSERVER=true docker compose -f infrastructure/compose/compose.yml \
  --env-file "$local_dir/local.env" -p "$stack_name" \
  --profile learning --profile workflow --profile shadow up --build --wait
~~~

The unseeded stack should safely abstain. Fixture authentication is required to use the owner view; the internal advice service is never published on the host. Only a reviewed operator can publish a snapshot
for an explicitly authorized opaque synthetic stream. Publication is not automatic. The
snapshot command takes an expected generation so a concurrent publication cannot silently
overwrite the active version. Start a new local stack at generation zero:

~~~sh
docker compose -f infrastructure/compose/compose.yml \
  --env-file "$local_dir/local.env" -p "$stack_name" \
  --profile shadow-admin run --rm child-snapshot \
  --stream "$approved_fixture_stream" --expected-generation 0
~~~

On a checkout upgraded to P11, this command stages a snapshot only; activation requires an independent reviewed release. See the [snapshot publication and rollback runbook](P10-Snapshot.md). Snapshots have exact stream watermarks, data and manifest digests, and a separately observed
committed availability time. A snapshot first available after a decision cannot be used for
prospective evaluation, even if it contains a backdated event. The owner-only
`GET /api/v1/goals/{goal_id}/learning?project_id=...` view shows diagnostics after
independent verification; it cannot change a goal or publish a model.

## Check the math and isolation

Use `python scripts/run_gates.py phase P10` and then
`python scripts/run_gates.py regression P10`. The fixtures demonstrate a uniform
Beta prior, posterior means of 19/22 and 12/22 for synthetic 18/20 and 11/20 samples,
correct credible intervals, exclusions, correction reversal, and a terminal tombstone.
The learner abstains if relevant evidence is unknown, sparse, stale, incompatible, or
too close to distinguish under the reviewed fixture policy.

The advice service runs on a separate private network. Its database role reads only the
active snapshot projection, not raw events. The shadow worker bounds the signed HTTP
response, validates every ranked strategy and number, and records timeout or rejection
without giving the advice authority. This is local fixture transport, not production
transport, and there is no L1–L3 activation, neural training, or live integration.
