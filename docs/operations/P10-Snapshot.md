# P10 learner snapshot operations

This pathway publishes synthetic aggregates to the private, read-only L0 advice service.
It does not change Buddy's plans, permissions, actions, or operational database.

- After the isolated learner has ingested the approved fixture stream, use the existing local
  Compose project and its private credentials. The dedicated operator service runs
  `docker compose --profile shadow-admin run --rm child-snapshot --stream <opaque-stream-id> --expected-generation 0`
  for its first activation. Use the namespace and env file from the same learner deployment. The
  operator role never receives Buddy's database credentials.
- Publish only explicitly approved stream IDs. Repeat `--stream` for each approved stream.
  A snapshot is a consistent learner-database cut of exact watermarks and aggregate counts, with
  separate digests for input receipt lineage, counts, code, configuration, and schema. Receipt
  evidence and raw task content never enter the snapshot, API, or CLI output.
- Use the generation returned by publication for the next compare-and-swap. A lost
  response can be recovered by checking the durable active version and generation in the private
  operator scope; an exact retry recovers visibility without creating a second model.
  The availability receipt can only be recorded after a different transaction commits and sees
  the active pointer. Until then, the advice service cannot return the version. A response based
  on a snapshot observed after the decision cutoff is diagnostic only.
- To roll back an eligible release with unchanged code and compatible schema, run the same
  operator service with `--rollback <learner-version> --expected-generation <current-generation>`.
  Old versions are retained, not rewritten. Once an included stream applies a correction or
  tombstone beyond a snapshot's watermark, the old snapshot cannot serve or be reactivated.
  Rebuild and publish a new snapshot of the corrected state.
- Restore the isolated learner from the approved [P09 archive procedure](P09-Archive.md), apply the
  authenticated tail, and publish the same reviewed streams. At the same per-stream watermarks, the
  data hash, state hash, statistics, and model version must match. Availability time is measured
  separately on each activation and will differ on restore.

Missing, corrupted, stale, or incompatible releases yield abstention, not a fallback into planning.
Run `make test-gate GATE=P10-T03` to verify the PostgreSQL activation, archive-replay equivalence,
corruption, generation, privilege, and post-tombstone regression checks.
