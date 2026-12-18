CREATE TABLE learner.cursors (
    stream_id text PRIMARY KEY CHECK (stream_id ~ '^stream_[0-9a-f]{32}$'),
    through_seq bigint NOT NULL DEFAULT 0 CHECK (through_seq BETWEEN 0 AND 9007199254740991)
);
CREATE TABLE learner.receipts (
    event_id text PRIMARY KEY CHECK (event_id ~ '^event_[0-9a-f]{32}$'),
    stream_id text NOT NULL REFERENCES learner.cursors(stream_id),
    seq bigint NOT NULL CHECK (seq BETWEEN 1 AND 9007199254740991),
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    kind text NOT NULL CHECK (kind IN ('verified_outcome', 'correction', 'tombstone')),
    UNIQUE (stream_id, seq)
);
CREATE TABLE learner.origins (
    stream_id text NOT NULL REFERENCES learner.cursors(stream_id),
    outcome_id text NOT NULL CHECK (outcome_id ~ '^outcome_[0-9a-f]{32}$'),
    event_id text NOT NULL UNIQUE REFERENCES learner.receipts(event_id),
    revision integer NOT NULL DEFAULT 0 CHECK (revision BETWEEN 0 AND 10000),
    tombstoned boolean NOT NULL DEFAULT false,
    PRIMARY KEY (stream_id, outcome_id)
);
CREATE TABLE learner.contributions (
    origin_event_id text PRIMARY KEY REFERENCES learner.origins(event_id),
    event jsonb NOT NULL CHECK (jsonb_typeof(event) = 'object')
);
CREATE TABLE learner.quarantine (
    stream_id text PRIMARY KEY REFERENCES learner.cursors(stream_id),
    at_seq bigint NOT NULL CHECK (at_seq BETWEEN 1 AND 9007199254740992),
    code text NOT NULL CHECK (code IN (
        'INVALID_ENVELOPE', 'IDENTITY_CONFLICT', 'INVALID_LINEAGE', 'INVALID_PAGE'
    )),
    first_seen_at timestamptz NOT NULL DEFAULT transaction_timestamp()
);
GRANT SELECT, INSERT ON learner.receipts, learner.quarantine TO child_ingest;
GRANT SELECT, INSERT, UPDATE (through_seq) ON learner.cursors TO child_ingest;
GRANT SELECT, INSERT, UPDATE (revision, tombstoned) ON learner.origins TO child_ingest;
GRANT SELECT, INSERT, UPDATE (event), DELETE ON learner.contributions TO child_ingest;
