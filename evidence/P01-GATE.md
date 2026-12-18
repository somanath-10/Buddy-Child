# P01 access, identity and inbox gate report

**17 December 2026 | Local gate: PASS | Owner acceptance: ACCEPTED.**
P00 is accepted. The tested P01 snapshot is a local working tree on base `96ffe1cb69fda3e232d653981457ed8830aad614`,
not a new commit. No push, hosted CI run, pilot deployment, or live provider was used.
Snapshot SHA-256 (source, tests, migrations, infrastructure, scripts, lockfiles, and API contract): `b1305c95dc2919cbdad06fddc268e531a87a40de444485770b2d1bfbad76b7b2`.

## Scope
P01 adds fixture-only authenticated project access, scoped inbox review and dismissal,
signed data-only webhook/email/messaging adapters, redacted audit events, and the isolated
loopback development proxy. A duplicate receipt resolves to the same inbox entry;
accept-to-draft, execution, and live providers are disabled. No architecture decision changed.

The six-agent review led to fixes in `src/buddy/gateway/access.py`,
`docs/operations/P01-OpenAPI.json`, `docs/operations/P01-Local-Access-and-Inbox.md`,
and `tests/security/test_access.py`: matching runtime error envelopes and documented API
responses, a portable Compose walkthrough, exact-token redaction checks, revoked/viewer
scope tests, and additional messaging fixture coverage.

## Commands and observed results

macOS arm64, CPython 3.12.13, Colima with Docker 29.5.2, pinned development dependencies,
private synthetic PostgreSQL data. Commands used the existing Colima socket,
an empty Docker client configuration, and the standalone Compose executable.

| Command | Exit | Result |
|---|---:|---|
| `.venv/bin/python -m ruff check --no-cache src migrations tests scripts/local_env.py scripts/run_gates.py` | 0 | All passed |
| `.venv/bin/python -m ruff format --check --no-cache src migrations tests scripts/local_env.py scripts/run_gates.py` | 0 | 44 files already formatted |
| `.venv/bin/python -m mypy --cache-dir <temporary-cache>` | 0 | No issues in 39 source files |
| `.venv/bin/python scripts/check_package.py` | 0 | Package check passed; 27 schema/example pairs validated |
| `.venv/bin/python scripts/run_gates.py regression P01 --output-dir <temporary-gates>` | 0 | 35 passed in 37.47 s across all 20 mandatory P00/P01 checkpoints |

Initial lint and typing runs caught import spacing and the FastAPI response mapping type;
both were corrected before the final run.

## Requirement coverage and evidence

| Checkpoint | Requirement IDs | Tests passed/collected per checkpoint | Result |
|---|---|---:|---|
| [P00-T01](P01/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P01/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P01/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P01/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P01/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P01/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P01/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P01/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P01/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P01/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P01/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P01/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P01/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P01/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 1/1 | PASS |
| [P01-T06](P01/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P01/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P01/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P01/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P01/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P01/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |

## Manual verification
The separate loopback demo on port 8013 used two synthetic owners. Liveness and readiness
returned `{"status":"ok"}`; unauthenticated `/api/v1/me` returned 401. Each owner saw one
distinct project and owner B received 404 for owner A's inbox. Two submissions of a signed
synthetic fixture returned 202 with one inbox ID; an invalid signature returned 401. Owner
A's review returned 200. SQL confirmed revision `0002_access_inbox`, one inbox event,
one review and zero workflow commands. See [owner walkthrough](../docs/operations/P01-Local-Access-and-Inbox.md)
to reproduce these checks. Use a fresh Compose project name and free local port for a separate walkthrough.

## Limits and rollback
No production auth, deployment, load benchmark, or hosted P01 CI claim. Edge limits were
checked locally; the application 429 was tested in the gateway, not benchmarked at the edge.
Before enabling P02 suggestion writes, bind suggestion source references to the same
inbox/project in the P02 migration and make historical revision tests independent of head.

The tests verified migration reruns, preservation of a pre-existing P00 outbox row, and
refusal of a destructive P01 downgrade. A full application rollback was not exercised.
Stop only the demo stack with Compose `down` (without `--volumes`) to retain its data.
For non-disposable data, back it up and use a reviewed restore or compatible application
rollback; do not force a schema downgrade that would drop inbox or audit material.

**Gate:** The owner approved P01 on 17 December 2026 and authorized proceeding to P02. Future required tests must still pass before advancement.
