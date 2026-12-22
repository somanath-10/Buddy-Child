# P09: Local verified-experience learner

This is a synthetic-only walkthrough. The learner makes no recommendations, changes no
model weights, and cannot affect protected Buddy actions. This profile does not enable live
GitHub, public ingress to the feed, or production operation.

## Start isolated services

From the checkout, create a new Compose name and a private credential file outside the
checkout. Keep the default user-facing API bound to localhost. Choose an unused local port
instead of 8020 if necessary.

~~~sh
umask 077
local_dir="$(mktemp -d "${TMPDIR:-/tmp}/buddy-p09-demo.XXXXXXXX")"
python scripts/local_env.py "$local_dir/local.env"
printf 'BUDDY_API_PORT=8020\n' >> "$local_dir/local.env"
stack_name="buddy-p09-demo-$(basename "$local_dir" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')"
docker compose -f infrastructure/compose/compose.yml --env-file "$local_dir/local.env" \
  -p "$stack_name" --profile learning up --build --wait
~~~

The learner runs in its own image with only child-ai code and shared data contracts. It has
credentials for its own PostgreSQL store and a local feed credential, not Buddy’s database
credentials. The feed’s database identity has scoped read and delivery-acknowledgment
functions only. The child store and the feed have no published ports. The learner checks a nonce-bound response signature on the private local wire. The
feed signs responses with its own key (`BUDDY_LEARNING_SIGNING_KEY` on the feed,
`CHILD_FEED_SIGNING_KEY` on the learner), which is separate from the bearer token and is
never sent; a party that observes only the bearer token cannot forge a response. Both
services refuse to start if the two values are equal. That
fixture credential is not a substitute for a production transport or security review.

## Run the evidence walkthrough

The regular learning-profile boot intentionally does **not** enroll every project or start a
publication. An empty allowed-stream list is normal. An authorized operator must explicitly
enroll the opaque stream for the intended synthetic project. To reproduce enrollment and
corruption/deletion scenarios end to end on generated data, use the test suite rather than
creating events or outcomes by hand:

~~~sh
python scripts/run_gates.py phase P09 --output-dir "$local_dir/p09"
python scripts/run_gates.py regression P09 --output-dir "$local_dir/regression"
~~~

Review P09-T01/T10 for rollback and the single eligible event, P09-T02/T03/T09 for duplicate
delivery, gaps and ACK validation, and P09-T05/T11/T12 for reviewed corrections, encrypted
archive recovery and irreversible tombstones. Write tests use only disposable PostgreSQL
databases and synthetic fixtures. The prior-phase regression also requires local Temporal,
Docker, and the pinned TLS MinIO fixture described in the [P07 walkthrough](P07-Local-Memory-Artifacts.md).
Do not use a real repository, real token, or production data with these commands.

## What to monitor

Keep the learner’s committed cursor separate from the feed’s delivery ACK. A missing ACK is
not a lost contribution. On a gap, the learner stops at its last contiguous sequence and
requests the missing data. An ID/digest collision or unsupported version requires a reviewed
replay or compatible reader, not a forced offset advance. The feed never synthesizes a missing
event. Older-than-floor reads require a verified checkpoint or archive. See the
[operator recovery walkthrough](P09-Archive.md). Restoring a learner
behind an already-stored ACK does not reset the feed offset; verify the archived prefix and
replay it before continuing on the live fixture feed.

An unavailable learner does not block Buddy. A local operational DB transaction error rolls
back the new outcome and the event together; an invalid safe projection is quarantined without
allocating a sequence. Keep quarantines and counts under review. Learning metadata is
allowlisted; no prompts, paths, repository names, personal identifiers, raw evidence, or token
values belong in feed payloads or logs. The opaque stream is still linked to a project inside
Buddy and must be handled as restricted operational metadata.

Use `docker compose ... --profile learning stop child-pull` to pause the learner while
checking backlog, then start it again. When cleaning up a smoke run, target only its unique
Compose project. Do not use `down --volumes` on a project that contains data you want to retain.

## Failed attempts

An attempt is labelled `failure` only when Verification launches the sandbox itself and sees
the pinned test fail before and after the change. A failure reported by the runner is a claim
that earns that second launch, never a label. Timeouts, launcher errors, unexpected exit codes
and a failure of the known correct change are recorded as `excluded`. The default
fixture always writes the correct change. To exercise the failure path, compose the worker
with `DockerSandbox.build(wrong_change=True)`: the Builder then makes one fixed wrong edit.
