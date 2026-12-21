# Learner snapshot operations (local, L0 only)

The P10 checkpoint demonstrated atomic activation and rollback. In the **current checkout (P11
registry and later)**, the snapshot writer can stage models, **not activate or roll them back**.
Only an independent review of the exact candidate and evidence digest can change the shadow
release. Do not use P10's legacy `--expected-generation` publication path on the current schema.

## Check freshness without changing anything

On the existing local synthetic deployment, use its private Compose namespace, env file and
current learner image. The following is a one-shot diagnostic, not a scheduler. Replace the
placeholder with an explicitly approved fixture stream; repeat `--stream` for each approved
stream in the release. There is no default and no discovery or enrollment of other streams.

~~~sh
docker compose -f infrastructure/compose/compose.yml --profile shadow-admin run --rm --no-deps \
  --entrypoint python child-snapshot -m child_ai.shadow_freshness \
  --stream <approved-opaque-fixture-stream>
~~~

The command compares up to 100 explicit stream IDs with learner-local applied cursors and the
visible P11 reviewed release in one repeatable, read-only database transaction. It uses the existing
snapshot operator identity (no new grants or credentials) and caps each query at three seconds.
It never stages, approves, refreshes, publishes, rewrites cursors or changes Buddy's behavior.

| JSON status | What it means at the reported database time |
|---|---|
| `current_at_local_cursors` | The exact reviewed model covers all named local cursors and is within the ranker's age limit. This does **not** prove upstream ingestion health, model quality, or that a particular query will receive advice. |
| `behind` | New events have been applied to the learner since the reviewed snapshot. `events_behind` is an exact count per named stream. |
| `expired` | The model's data cutoff exceeds the ranker's freshness limit; inspect `events_behind` separately. Re-staging identical bytes does not reset the original data cutoff. |
| `unknown_stream` | At least one requested stream has no learner cursor. Check fixture configuration; the diagnostic does not initiate ingestion. |
| `scope_mismatch` | The reviewed snapshot's stream set is not exactly the named scope. No foreign stream ID, model identity, or watermarks from the other scope are printed. |
| `no_visible_reviewed_snapshot` | There is no currently visible reviewed release. An empty registry, a pending review, missing post-commit receipt, or a later correction/tombstone can all cause this; this is not approval to publish. |

For exact matches, the report includes the generation, model version, candidate and evidence
digest, snapshot data/state digests, actual per-stream marks, data cutoff and availability time.
There are no raw events, task contents or statistics. Exit zero means the diagnostic ran, **not**
that the release is current; interpret the JSON status. Bad input, incompatible manifests, denied
access, or a failed/timed-out query exit nonzero rather than reporting a healthy model. Do not
treat this readout as a release receipt or as input to Buddy's planner.

The JSON explicitly marks upstream delivery and quarantine as unchecked. The snapshot operator
cannot read the ingestion quarantine and does not call the upstream service. Use the separate
one-shot learner poll below for operational diagnosis; a matching local model is not a signal
that the producer is delivering or that a stream is ingesting.

### Diagnose one learner poll

In the private local synthetic Compose project, the pull worker's normal `--once` mode
prints aggregate counts for the bounded stream-list page: applied events, checked streams,
quarantines, streams requiring a checkpoint, and sequence gaps. The `continuation` flag means
the feed returned a next-page cursor; that next page can be empty. A zero-work page reports `idle_in_page`; if any checked stream is blocked,
the status is `degraded` (exit 2) even when another stream made progress. A failed request
still fails the command (exit 1). Streams not returned in that page were not checked.
The summary contains no event data, credentials, or stream IDs. Unlike the freshness readout,
this is a normal pull: it can apply events and acknowledge committed cursors.

## Stage or review separately

- To stage current aggregates, use the same Compose service with its normal entrypoint:
  `child-snapshot --stage --stream <approved-opaque-fixture-stream>`. Repeat `--stream` only for
  the exact approved scope. Stage returns an immutable version, not an activation. See the
  [P11 evaluation and separate review procedure](P11-Local-Evaluation.md#release-and-stop-controls)
  for the dataset/evidence binding. The P11 reviewer also owns eligible rollback.
- A snapshot contains exact input lineage, state, code, configuration, schema and watermarks.
  Visibility requires a post-commit receipt. A cutoff after a decision cannot supply prospective
  advice for that decision. A correction or tombstone beyond a covered watermark prevents the
  superseded snapshot from serving or being reactivated.
- For recovery, restore a fresh isolated learner from the [P09 archive procedure](P09-Archive.md),
  apply the authenticated tail, then stage the same reviewed scope. At identical per-stream
  watermarks, the data hash, state hash, statistics and model version must match. Availability
  time is measured separately after release.

Run `make test-gate GATE=P10-T03` for historical P10 snapshot behavior and
`make test-gate GATE=P11-T04` for the current registry and freshness CLI. This diagnostic
does not implement automatic publication or incremental/segmented P09 archives.
