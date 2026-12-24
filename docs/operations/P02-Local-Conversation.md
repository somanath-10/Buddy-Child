# P02 local conversations and intent drafts

P02 adds owner-scoped conversations, editable intent drafts, and an explicit inbox suggestion decision. It does not commit goals, schedule work, run tools, contact a real model provider, or allow deployment. The two fake profiles are deterministic and local.

[OpenAPI snapshot](P02-OpenAPI.json) · [Migration and grants](../../migrations/buddy/OWNERSHIP.md)

| Route | What to send |
|---|---|
| POST `/api/v1/conversations` | `project_id` to start an empty conversation |
| POST `/api/v1/conversations/{id}/messages?project_id=…` | `owner_words`; returns a scoped draft |
| POST `/api/v1/intent-drafts` | `project_id` and `owner_words` |
| GET/PATCH `/api/v1/intent-drafts/{id}?project_id=…` | PATCH takes `expected_version` and an explicit edited proposal. `confidence` is the model's advisory hint: an edit clears it, so send `null` or omit it; a number returns 422 `DRAFT_CONFIDENCE_READ_ONLY` |
| GET/POST `/api/v1/inbox/{id}/suggestions?project_id=…` | POST takes the inbox item's `expected_version` and summarizes the inbox as untrusted data |
| POST `/api/v1/suggestions/{id}/decision?project_id=…` | `Idempotency-Key` and `{"decision":"accept","expected_version":1}`, or `dismiss`; acceptance returns a draft ID only |

## Owner walkthrough

1. Start a disposable stack and generate a synthetic owner token using the [P01 walkthrough](P01-Local-Access-and-Inbox.md). Use an unused local port.
2. Set `project_a` to the ID returned to owner A. POST to `$base/api/v1/intent-drafts` with the owner A bearer token and `{"project_id":"<project_a>","owner_words":"Review my demo repo, do not deploy."}`. Expect HTTP 201, a `DRAFT`, target `demo`, and `deploy: false`. The demo target is a local fixture label, not authorization to access a repository.
3. Submit `"Fix it"` as owner words. Expect `CLARIFY`. A repository not mapped to the project also remains `CLARIFY`. Reuse owner B's token to read A's draft and expect 404. For owner A, PATCH with the expected version; a stale version returns 409.
4. Admit one synthetic signed inbox event. Summarize it with its version. Its summary remains untrusted data. Explicitly accept its suggestion with an idempotency key; repeating the same request returns the same draft ID, without a goal or workflow command.
5. Run `make test-phase PHASE=P02`, `make test-regression THROUGH=P02`, and `make check`. The model gate probes malformed output, timeout, rate-limit fallback, trusted route denial, and concurrent reservations with fake providers. None of these tests needs an API key.

The store retains original owner text and provenance independently from generated fields. Audit records contain identifiers and outcome categories, not raw messages or credentials. Usage rows record bounded integer amounts in a single currency; unknown provider outcomes retain the reservation. Destructive schema downgrade is disabled. Stop only a disposable demo with Compose `down` without `--volumes` to retain evidence.

## Retrying a direct draft on the current schema (0019+)

For either draft-producing POST above, send one `Idempotency-Key` header. A
random UUID per deliberate owner submission works. Preserve it while retrying
the same submission; don't use the message text as a key. Omission retains the
legacy behavior (a new draft attempt on each POST). Keys accept 1–128 ASCII
letters, digits, periods, underscores, hyphens or colons, starting with a
letter or digit. A malformed or repeated header returns HTTP 422.

A key is scoped to the authenticated owner and project; its binding includes
the conversation (or direct draft route) and the exact validated owner words.
A completed replay returns HTTP 201 and the same draft ID in its **current**
state, including later edits. Changing the request under that key returns
409 `IDEMPOTENCY_CONFLICT`. A claim without a confirmed draft returns
409 `DRAFT_REQUEST_PENDING`, including after a process interruption. Retry
with the **same** key to check for completion. Do not mint a new key in
response to a timeout. A terminal model failure replays its original 503
code without another model call. From migration `0024`, an attempt that ends
without a model outcome releases its claim, so a retry with the same key runs
again: `MODEL_CAPACITY_BUSY` (HTTP 503, `retryable: true`, no provider was
called), a database failure, an unexpected server error or a cancellation. A
committed draft or a recorded model failure is never released. From migration
`0033`, each keyed attempt holds its claim for a five-minute lease, well beyond
the model gateway's own deadline. If its process stopped, retries with the same
key return `DRAFT_REQUEST_PENDING` until the lease ends; the next retry then
takes the claim over and runs again under the same draft ID (with its own
model budget scope). The earlier attempt is fenced: it can no longer commit a
draft, record a failure or release the claim, and if it is still running it
gets 409 `DRAFT_REQUEST_PENDING`. A settled claim, or one whose draft was committed, is never taken over. Claims
written by binaries from before `0033` have no lease and stay pending.
A model failure body says `retryable: true` only when the same request may
succeed later: `MODEL_CAPACITY_BUSY`, `MODEL_TIMEOUT`, `MODEL_RATE_LIMITED`,
`MODEL_PROVIDER_ERROR` or `MODEL_RESERVATION_EXPIRED` for an inbox summary or
a draft request without a key. A keyed draft request replays any recorded
model outcome, so only `MODEL_CAPACITY_BUSY` is retryable there. The table stores hashes and IDs, not owner text, raw client
keys, provider messages, or credentials. Normal model fallback and repair
limits within the original request are unchanged.

Apply the additive migration before deploying keyed clients. For rollback,
disable keyed submissions or revert the client/server while retaining the
receipt table and draft data. Do not delete pending claims to restart work.
