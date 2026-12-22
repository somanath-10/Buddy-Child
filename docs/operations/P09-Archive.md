# P09 local learning recovery

This runbook applies to synthetic streams only. The learner cannot access Buddy's databases, issue
reviews or archive data. No public endpoint can append reviews or advance the feed replay floor.

## Reviewed corrections

Verification owns the original outcome. An authorized offline reviewer uses
`buddy.verification.corrections.apply_review` under `buddy_learning_reviewer` with the original
opaque event ID, the next correction revision, the trusted review reason, and the independent
evidence digest. The service derives the label from the reviewed predicates. Owner feedback alone
can record an unknown diagnostic; it cannot record a success. The independent evidence digest
remains in Verification's audit table and does not enter the learner feed.

Repeating the exact review yields the same event and advances neither revision nor sequence.
A different review at that revision is rejected. An authorized deletion or retention tombstone
withdraws the effective learner contribution and leaves only the deduplication/sequence lineage
needed to prevent replay or resurrection. It does not delete or change the original operational
verification record. P09 does not install an automatic retention or deletion job.

## Create a checkpoint and replay

1. Verify that every enrolled consumer ACKed the desired prefix. Record separate operator
   approval for that exact stream and sequence. The approval ID on the receipt is an audit
   reference, not a privilege token. The operator identity is the authorization boundary.
2. Use a dedicated connection in autocommit mode with the restricted `buddy_learning_archive`
   role and `buddy.learning_boundary.archive.checkpoint`. Supply the approved stream/sequence,
   approval ID, a 32-byte AES key from the offline secret store, and a new path in a private
   archive directory (mode 0700, owned by the operator). Keep the key separate from the file.
3. The operator tool exports only the canonical sanitized event bytes, fsyncs the encrypted file,
   validates readback, and records exact ciphertext and prefix digests in the immutable receipt.
   Only then does it advance the replay floor. P09 allows at most 10,000 events and 16 MiB per
   complete prefix; it intentionally retains the immutable operational rows, including tombstones.
   A missing ACK, bad readback, identity mismatch, or DB failure leaves the floor unchanged.
   Retry with the same reviewed file or move a damaged orphan aside after review; never overwrite a
   validated archive. Preserve the exact receipt and protected backup together.
4. If the learner reports `CHECKPOINT_REQUIRED`, use a fresh isolated learner database, the
   approved archive, and its exact receipt from `restore_receipt` or the operator's trusted
   backup. With the key, `open_archive` authenticates the full prefix and verifies schema,
   stream, sequence, deduplication keys and digests before returning events. Apply these through
   the regular `Store.apply` transaction, then resume learner-initiated pulls from its durable
   cursor. Compare the recovered state digest with a trusted digest at an identical watermark.
5. Never set either cursor or ACK manually. A restored learner skips ACKs below Buddy's stored
   offset, repeats the exact receipt at that offset, and then continues normal monotonic delivery.
   A quarantined learner store stays blocked and is preserved for review; recovery uses a fresh
   store and the approved authentic prefix and tail. New enrollment behind an existing floor
   requires a separately reviewed bootstrap; it must not fabricate prior ACKs.

The tested P09 pathway uses a private local archive file and separate synthetic databases, not a
production KMS, external backup service, cross-region replication, or physical event deletion.
Run P09-T05, P09-T11, and P09-T12 for review and recovery evidence.

## Operator commands

`python -m buddy.learning_boundary.operate` wraps the reviewed actions. Each one connects as a
restricted database role that cannot log in until an administrator enables it. Actions that
change something are a **dry run unless `--apply` is given**.

| Command | Role | Effect |
|---|---|---|
| `streams --project-id <uuid>` | `buddy_learning_operator` | Lists opaque streams, offsets and enrollment |
| `enroll --stream <id> --approval-id <uuid>` | `buddy_learning_operator` | Lets the learner read one stream. Refused behind an archive floor |
| `quarantined --stream <id>` | `buddy_learning_operator` | Lists held event IDs |
| `retry-quarantined --event <id> --approval-id <uuid>` | `buddy_learning_operator` | Publishes one held event after a scrubber fix. Fields and labels cannot be supplied |
| `correct --event <id> --revision <n> --reason <reason> --evidence-digest <sha256>` | `buddy_learning_reviewer` | Appends a reviewed correction or tombstone |
| `checkpoint --stream <id> --through <n> --output <file> --key-file <file> --approval-id <uuid>` | `buddy_learning_archive` | Archives an acknowledged prefix |

## Producer restored to an earlier point

A restored Buddy database can reuse sequence numbers. The learner sends the ID and digest of
the last event it applied, and the feed refuses with `LINEAGE_MISMATCH` if its history
differs. That stream is quarantined for review; the learner's cursor and counts are not
rewound. Recover with a fresh learner store and an approved archive, as described above.
