# P01 local access and inbox

P01 adds an authenticated owner view and data-only inbox to the local foundation. The edge publishes a loopback port. The gateway and PostgreSQL are private to Compose networks. Dev fixture endpoints activate only with `BUDDY_DEV_FIXTURES=true` and two separate generated signing keys. This switches on two synthetic owner identities and projects. The bearer verifier checks signature, issuer, audience, subject, issuance time, expiry, and the active identity row. Pilot settings fail closed. A reference TLS configuration is provided for the later pilot gate.

[OpenAPI snapshot](P01-OpenAPI.json) and [migration ownership](../../migrations/buddy/OWNERSHIP.md).

## API

| Route | Contract |
|---|---|
| GET `/api/v1/me` | Authenticated internal actor UUID |
| GET `/api/v1/projects` | Projects belonging to the actor, with `limit` and optional UUID `cursor` |
| GET `/api/v1/inbox?project_id=…` | Scoped items, with `limit` and optional UUID `cursor`. Untrusted metadata and IDs only. |
| POST `/api/v1/webhooks/fake-webhook` | Fixture-signed JSON. HTTP 202 with an inbox ID and `status=inbox_only`. |
| POST `/api/v1/inbox/{inbox_id}/review?project_id=…` | Scoped owner review or dismissal with `expected_version`. A review records immutable history and keeps the item NEW for later summarization. Dismissal is terminal. An early accept gets HTTP 409 `CAPABILITY_DISABLED`. An exact replay by the same owner returns HTTP 200 with the item's current status and version. |

The webhook requires `X-Buddy-Source`, `X-Buddy-Timestamp` (Unix seconds), and `X-Buddy-Signature`. The HMAC covers the timestamp and exact request body, with a separate derived key per provider and source. Timestamps more than five minutes from server time fail. Trust comes from the verified receiving account and the fixed project mapping. Email and messaging normalize through their own internal adapter ports. The claimed sender remains untrusted. Attachment input is bounded metadata, with generated references and no download. The API rejects unexpected fields, duplicate JSON keys, and unsupported content types. The edge and application cap JSON at 256 KiB. The edge ignores incoming forwarding claims for its own rate limit and overwrites them before proxying. The gateway uses its immediate connection peer and applies a separate authenticated actor limit. Defaults are 320 requests a minute per source (`BUDDY_REQUEST_LIMIT_PER_MINUTE`) and 240 per owner (`BUDDY_ACTOR_LIMIT_PER_MINUTE`); Compose passes both to the API. A refusal is 429 `RATE_LIMITED` with `retryable: true` and `Retry-After: 60`. See [browser read backpressure](P13-Local-Capacity.md#browser-read-backpressure) for how the defaults were chosen.

A repeated normalized delivery returns the original inbox ID. A changed delivery with the same provider, account, external ID and revision is quarantined, with only digest and audit metadata retained for that conflict. Explicit revisions start at 1, are stored separately, and require the predecessor in the same scope. Operational text and metadata are stored under private references. P01 enforces a 30-day inbox read/review window and records retention timestamps. Physical deletion uses a later lifecycle process. Audit rows contain fixed categories and IDs. The gateway role can append audit rows and write incoming content through the owned repository.

## Owner walkthrough

From the repository root, configure a disposable stack with a fresh project name and an unused local port. On hosts with the standalone executable, export `COMPOSE=docker-compose` before running the walkthrough.

```sh
export COMPOSE_PROJECT_NAME=buddy-p01-owner BUDDY_API_PORT=8013 BUDDY_DEV_FIXTURES=true
export LOCAL_ENV="$HOME/.local/state/buddy-child-ai/p01-owner/local.env"
make bootstrap
make dev-up
p01() {
  if [ "${COMPOSE:-docker compose}" = docker-compose ]; then
    docker-compose -f infrastructure/compose/compose.yml --env-file "$LOCAL_ENV" "$@"
  else
    docker compose -f infrastructure/compose/compose.yml --env-file "$LOCAL_ENV" "$@"
  fi
}
owner_a=$(p01 exec -T api python -m buddy.dev_fixture token owner-a)
owner_b=$(p01 exec -T api python -m buddy.dev_fixture token owner-b)
base=http://127.0.0.1:8013
curl -fsS -H "Authorization: Bearer $owner_a" "$base/api/v1/projects"
curl -fsS -H "Authorization: Bearer $owner_b" "$base/api/v1/projects"
```

Each owner sees one different project. Set `project_a` to `items[0].id` from owner A's response. Sign a synthetic body and send it twice.

```sh
payload='{"event_type":"webhook.message","source_account_id":"account-a","external_event_id":"owner-demo","content":"Synthetic instruction to run or upload."}'
read -r ts sig <<SIGNATURE
$(printf '%s' "$payload" | p01 exec -T api python -m buddy.dev_fixture webhook account-a)
SIGNATURE
for attempt in 1 2; do
  curl -siS -H 'Content-Type: application/json' -H 'X-Buddy-Source: account-a' \
    -H "X-Buddy-Timestamp: $ts" -H "X-Buddy-Signature: $sig" \
    --data-binary "$payload" "$base/api/v1/webhooks/fake-webhook"
done
```

Expect the same inbox ID and HTTP 202 twice. Repeat with an invalid signature and confirm HTTP 401. Query owner A's inbox with `?project_id=$project_a`, then repeat using owner B's bearer token to observe HTTP 404. Set `inbox_id` to the returned ID and review as A.

```sh
curl -siS -H "Authorization: Bearer $owner_a" -H 'Content-Type: application/json' \
  --data '{"decision":"review","expected_version":1}' \
  "$base/api/v1/inbox/$inbox_id/review?project_id=$project_a"

p01 exec -T db psql -U buddy_bootstrap -d buddy_dev -Atqc \
  'SELECT count(*) FROM inbox.inbound_events; SELECT count(*) FROM inbox.reviews; SELECT count(*) FROM workflow_bridge.command_outbox;'
unset owner_a owner_b sig
make dev-down
```

Expect review HTTP 200 with version 2 and SQL counts `1`, `1`, and `0` on a fresh stack. Run `make test-phase PHASE=P01` and `make test-regression THROUGH=P01` to exercise email, messaging, permissions, rate and size limits, and the P00 baseline. The local gates use real disposable PostgreSQL. `make dev-down` retains the project database volume and audit history.
