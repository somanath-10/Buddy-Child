# P13: Local release-candidate review

This checkout is a local, synthetic release candidate only. A test result does not grant
approval to publish a branch or pull request, call a real model, deliver push or messaging,
spread real audio, deploy the application, or activate learner influence.

## Open the verified local UI

Use a dedicated local Docker socket and the project environment. From the checkout,
install the pinned Python and web inputs, then start the local fixture:

~~~sh
make bootstrap
(cd apps/web-console && npm ci && npm run build)
uv run --locked python scripts/signal_desk_local.py up
~~~

Then run the preview in another terminal:

~~~sh
uv run --locked python scripts/signal_desk_local.py preview
~~~

The default preview is `http://127.0.0.1:4173/`, with the API at
`http://127.0.0.1:8021`. The helper creates a named local Compose project in its own
private state directory. If either port is occupied, use a fresh private `--state-dir`
outside the checkout and choose both ports on the first `up`. The helper preserves that
project and those ports on subsequent calls. It never publishes beyond localhost or
changes your default Docker context.

For fixture sign-in, run `uv run --locked python scripts/signal_desk_local.py token` on the same Mac and
paste the short-lived synthetic owner bearer into the preview. Do not put it in source
files, a browser URL, or shared screenshots. `uv run --locked python scripts/signal_desk_local.py stop`
stops only that fixture stack and keeps its Compose data volumes intact. The preview
terminal is stopped separately with Ctrl+C.

## Review before any future pilot

- Use the [phase ledger](../../PHASE-LEDGER.md) and linked reports. Require all mandatory
  checkpoints; an optional live check, a failure, or a skip is not validated behavior.
- Confirm the [console walkthrough](P12-Local-Signal-Desk.md) with separate draft commit,
  authenticated questions, exact approval, and read-only notification links. The fixture
  must still say it is local and has no live integrations.
- Run the frozen [learner evaluation](P11-Local-Evaluation.md). Uncertainty remains explicit;
  compatibility, recovery, or a good-looking synthetic score does not authorize inference
  influence. Keep L0 and explicit independent review.
- Review the measured hardware, backpressure, error rates and recovery limitations in the
  release evidence. A single Mac/VM fixture does not establish multi-node, provider,
  10,000-user, or production capacity.
- Record the exact reviewed artifact digests, image IDs, flags, rollback owner, open findings,
  and restoration evidence. A live pilot or rollout requires separate confirmation. Do
  not wave away unresolved severe findings or missing measurements.

For the complete gate, use the [prepare, scan, and release workflow](P13-Local-Release.md).
It defines the pinned Python/Node inputs, TLS object-store fixture, disposable Android AVD and
independent scan for the exact prepared images. This demo preview is not a release gate.

The recorded prior scan is blocked by unresolved serious image findings. It is historical
evidence, not input for the two-stage release gate. There is no release seal.
A missing emulator fails the complete local gate on purpose. A portable CI subset cannot
replace the end-to-end release gate. Do not aim the tests at a personal phone or production.
