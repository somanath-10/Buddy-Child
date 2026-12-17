# P00 Foundation gate report

Verified on **17 December 2026**. **Technical checks passed. Phase status is BLOCKED pending the owner's walkthrough and ADR acceptance.** Prior accepted phase is none. The tested P00 implementation is commit `1e4036896638570d4a7f957b73c9965b1498a5d5` on [`somanath-10/Buddy-Child` main](https://github.com/somanath-10/Buddy-Child). [Fresh checkout and hosted CI evidence](P00/checkout-and-hosted-ci.json).

## Objective and implementation

P00 establishes a reproducible local gateway and PostgreSQL baseline. The only HTTP routes are GET `/health/live` and GET `/health/ready`. The gateway generates request and correlation IDs, returns a stable error envelope, and probes PostgreSQL under a deadline. Fake mode is required. Protected writes, learner L0, Researcher, Comms, optional integrations, and pilot operation are disabled at this phase.

The Workflow Bridge owns an append-only command outbox with immutable UUID references, a unique logical command ID, and a restricted PostgreSQL write role. An exact resubmission resolves to the same row. A changed reference under the same ID raises a conflict. The outbox writes in the caller's transaction. The typed direct call and the volatile progress bus have separate interfaces. The bounded bus drops an over-capacity hint without any SQL or business-state call. The P00 role grants and migration metadata are in [migration ownership](../migrations/buddy/OWNERSHIP.md). The full one-writer source matrix remains [architecture doc 11](../docs/architecture/11-Authority-Data-and-Action-Contracts.md).

The locked tools, local Compose stack, manifest validator, pytest gate runner, CI workflow, and secret scan provide the phase entry points. The runner fails for unknown or empty selections and for skipped mandatory tests. Later services and workflows remain scheduled by the documented phase sequence.

## Architecture decisions and review

| Decisions | P00 disposition |
|---|---|
| A01–A07 | Followed the modular monolith and isolated-role design. Selected the documented Python, FastAPI, Pydantic, SQLAlchemy, Alembic, and PostgreSQL baseline. Temporal, providers, policy execution, and sandbox deployment are assigned to their documented phases. |
| A08–A15 | Implemented the initial command-outbox infrastructure, deterministic test entry points, local Compose, and review gates. Kept the documented learning, storage, UI, and single-owner design for their owning phases. |
| A16–A23 | Enforced P00 migration ownership and dependency boundaries. Added distinct direct, volatile, and durable ports. Kept owner decisions, notifier, provider routing, catalog, artifact, and learner interfaces on the documented schedule. |
| A01–A23 acceptance and freeze | Pending owner review. Engineering review selected no deviation from the V2 stack, authority model, acceptance criteria, or phase scope. |

The P00 outbox is a foundation bridge, with no relay or dispatch. The owned port and migration leave P04 responsible for workflow start and signal delivery state. Same-process Python modules rely on trusted composition and import checks. PostgreSQL grants enforce separate database principals.

## Environment

| Component | Observed or pinned value |
|---|---|
| Developer host | macOS 26.2, arm64, 10 logical CPUs, 16 GiB RAM |
| Disposable Docker host | Colima 0.10.3, 2 vCPU, 2 GiB RAM. Docker server 29.5.2 aarch64 and Docker Compose 5.5.1 |
| Python and packaging | CPython 3.12.13, uv and bundled uv build backend 0.11.3. Runtime and test dependency hashes in `uv.lock`. Linux uv wheel hashes in `infrastructure/compose/uv-requirements.txt`. |
| Application | FastAPI 0.168.1, Pydantic 2.14.4, Pydantic Settings 2.16.4, SQLAlchemy 2.0.48 with asyncio, Psycopg 3.3.10, Alembic 1.20.1, Uvicorn 0.58.0 |
| Local images | Python 3.12.13 slim Bookworm and PostgreSQL 16.15 Bookworm, both pinned by multi-architecture image digest with arm64 run locally |
| Quality tools | pytest 9.2.0, Ruff 0.17.7, mypy 2.5.0, Gitleaks 8.30.1, actionlint 1.7.12 |
| Runtime baseline | One API process, 2 DB connections with zero overflow, 2 s readiness deadline, 1 s statement timeout, 64 volatile hint slots by default, loopback API, private dev DB, named volume |

The `uv.lock` SHA-256 is `bd02508a4ebcc53b4e6225adc750aa4698816151396ad1910d516227c8da9489`. The `0001_foundation.py` SHA-256 is `5dd8aad68bf80c33d9fdc5f5a5ebab9c9d72ffb099aef0b5a3930bcb084c82bd`.

Official references reviewed for selecting versions and checking runtime behavior. [uv containers](https://docs.astral.sh/uv/guides/integration/docker/), [uv bundled build backend](https://docs.astral.sh/uv/concepts/build-backend/), [SQLAlchemy PostgreSQL dialect](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html), [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html), [PostgreSQL 16 grants](https://www.postgresql.org/docs/16/sql-grant.html), [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order/), [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/), and [GitHub workflow security](https://docs.github.com/en/actions/reference/security/secure-use).

## Requirement coverage and checkpoint evidence

The linked JSON records the local test results per checkpoint. The phase assessment also includes the documented checkout, hosted CI, and owner verification requirements.

| Gate and required traceability IDs | Observed local result | Full checkpoint |
|---|---|---|
| [P00-T01](P00/P00-T01.json), R7_4.01 | Fresh clone of `main` bootstrapped from the lock. Compose started on pinned images, reported revision `0001_foundation` and both probes returned 200. PostgreSQL had no published Compose port. [Checkout evidence](P00/checkout-and-hosted-ci.json). | PASS |
| [P00-T02](P00/P00-T02.json), R7_3.01 | Fresh checkout and hosted Actions ran locked sync, lint, typing, handbook validation and all 20 tests. Hosted workflow lint also passed. [GitHub Actions run](https://github.com/somanath-10/Buddy-Child/actions/runs/49998205698). | PASS |
| [P00-T03](P00/P00-T03.json), R2_7.06, R4_5.01, R6_6.01, K06 | Forbidden imports rejected on four synthetic edges, insecure environment options rejected, gateway rejects bootstrap identity | PASS |
| [P00-T04](P00/P00-T04.json), ENG-P00-T04 | Real PostgreSQL stop gave live 200 and ready 503. Restart restored ready 200. | PASS |
| [P00-T05](P00/P00-T05.json), ENG-P00-T05 | Started with an empty database. Upgrade and rerun left the same table and revision, with zero outbox rows. P00 is the prior-schema baseline. | PASS |
| [P00-T06](P00/P00-T06.json), ENG-P00-T06 | Gitleaks found zero detected leaks in the source and captured service logs. The synthetic input canary was absent from response and logs. CI uses local services and does not read provider secrets. | PASS |
| [P00-T07](P00/P00-T07.json), R2_8.06, R2_9.01, R5_1.01, F04 | 22 owned record families in doc 11. One source outbox writer. Four independent PostgreSQL roles denied operational privileges. Gateway can probe PostgreSQL but is denied outbox and DDL access. | PASS |
| [P00-T08](P00/P00-T08.json), R2_9.01, R2_9.02, F10 | Dropped hint left direct owner version at 1. Open transaction exposed zero rows. Rollback and retry left one committed row. Four concurrent submissions produced one logical row. | PASS |
| [P00-T09](P00/P00-T09.json), R7_3.01, K06, X05 | Unknown ID returned 2. An empty selection and skipped dependency returned nonzero and reported NOT RUN and BLOCKED. Regression generated nine rows. | PASS |
| Prior accepted phase regressions | P00 is the initial phase. `make test-regression THROUGH=P00` verified the baseline. | Applicable P00 baseline covered |

## Commands and observed results

The local Make commands used the Colima Docker socket via `DOCKER_HOST`, an isolated empty `DOCKER_CONFIG`, `COMPOSE=docker-compose`, and the pinned tools on `PATH`. The default Docker context referenced a missing Desktop daemon and credential helper. Selecting the isolated socket and client configuration fixed both dependencies for verification.

| Command | Exit | Observed |
|---|---:|---|
| Initial `git status --short --branch` | 128 | The original supplied workspace had no Git repository. |
| `git init -b main`, `git fetch --no-tags origin main`, `git diff --cached --check`, `git push origin HEAD:refs/heads/main` | 0 | Initialized the local workspace and published the P00 replacement as a direct descendant of the previous remote `main`. Staged diff check was clean. |
| `git clone --branch main --single-branch https://github.com/somanath-10/Buddy-Child.git <empty-checkout>` | 0 | Fresh checkout resolved to `1e4036896638570d4a7f957b73c9965b1498a5d5`. Git status was clean before and after the verification. |
| `uv sync --locked` and `uv lock --check` | 0 | 47 resolved packages in the final lock. |
| `make ci` from the fresh checkout | 0 | Locked bootstrap, Ruff lint and format verification, mypy with 16 source files checked, handbook validation, and 20 tests passed in 15.12 s. Zero skips. |
| `make test-unit test-integration test-contract test-security` | 0 | 14 unit, 6 integration, 3 contract, and 13 security selections passed. Test categories overlap. |
| `make test-gate GATE=P00-T01` | 0 | One local Compose and PostgreSQL test passed. |
| `make test-phase PHASE=P00` | 0 | 20 tests passed across 9 checkpoint IDs. Zero skips. |
| `make test-regression THROUGH=P00` (via `make ci`) | 0 | 20 tests passed across 9 checkpoint IDs. Zero skips. |
| `uv run --locked python scripts/check_package.py` | 0 | 40 source boxes, 151 mapped requirements, 159 gate IDs, 27 schema/example pairs, 66 invalid schema mutations, and 44 semantic cases validated. |
| `actionlint .github/workflows/ci.yml` | 0 | No workflow lint findings. |
| `gitleaks dir . --redact --no-banner --config .gitleaks.toml` | 0 | No detected source leaks. |
| Hosted `actionlint` and `make ci` | 0 | Job `foundation` succeeded on Ubuntu. Hosted logs show 20 tests passed in 31.79 s and all 9 P00 checkpoint IDs passed. [GitHub Actions run](https://github.com/somanath-10/Buddy-Child/actions/runs/49998205698). |

Initial P00 run found a cross-platform dependency issue. SQLAlchemy's async bridge worked in the Linux container but was absent in the macOS ARM64 dependency resolution. Adding the SQLAlchemy asyncio extra made the greenlet dependency explicit. The tests switched to Starlette's supported HTTPX2 client. The pre-fix run finished with 16 passed and 2 failed. Subsequent runs exercised setup and shutdown successfully.

The developer walkthrough used a clean source copy without a pre-existing virtual environment and a new Compose project and named volume. `make bootstrap`, `make dev-up`, and `make migrate` each exited 0. The two curl probes returned 200 with `{"status":"ok"}`. After Compose stopped PostgreSQL, curl observed live 200 and ready 503. After `up -d --wait db`, readiness returned 200. The SQL check `SELECT version_num FROM alembic_version; SELECT count(*) FROM workflow_bridge.command_outbox;` returned `0001_foundation` and `0`. Gitleaks scanned the captured API and migration logs and found zero detected leaks. `make dev-down` exited 0 and `docker volume inspect` confirmed the named volume was retained. The [outage evidence](P00/P00-T04.json) records the response latency for the single stop sample. System capacity and recovery objectives require later phase tests.

## Owner verification and rollback

1. From the project root, run `make bootstrap`, `make dev-up`, then `make migrate`. Confirm `make migrate` prints “Local schema is at Alembic head.”
2. Run `curl -i http://127.0.0.1:8000/health/live` and `curl -i http://127.0.0.1:8000/health/ready`. Confirm HTTP 200, JSON `{"status":"ok"}`, and UUID request and correlation headers on each response.
3. Set `BUDDY_P00_FILE="$HOME/.local/state/buddy-child-ai/p00/local.env"` and run `docker compose -f infrastructure/compose/compose.yml --env-file "$BUDDY_P00_FILE" stop db`. Check live returns 200 and ready returns 503. Run the same Compose prefix with `up -d --wait db`, then check readiness returns 200.
4. Run `make test-gate GATE=P00-T07`, `make test-phase PHASE=P00`, and `make check`. Inspect the approved result and scope against the [ledger](../PHASE-LEDGER.md). [Command alternatives](../docs/operations/P00-Local-Foundation.md).
5. Review the [hosted job](https://github.com/somanath-10/Buddy-Child/actions/runs/49998205698/job/154117870907) and the proposed A01–A23 decisions after your walkthrough. Record acceptance in the ledger.

To roll back the local service, use `make dev-down` with the same project and credential file. This removes the containers and network and retains the named volume. Retain the credential file with that volume. Use a forward migration or restore a verified copy for schema remediation. Alembic explicitly refuses the P00 downgrade to preserve the outbox and migration history.

The replacement deleted 56 legacy paths and updated five shared paths at the tip of `main`. The previous remote tree is preserved at `a9c0517b3be07ed0f133ce6666412e58eb924865`. To restore it, review the current branch and revert the evidence and implementation commits in reverse order with new commits. Confirm the resulting tree against the previous commit before a normal push.

## Changed files

| Area | Paths |
|---|---|
| Tooling | `pyproject.toml`, `uv.lock`, `.python-version`, `Makefile`, `.env.example`, `.gitignore`, `.dockerignore`, `.gitleaks.toml` |
| Gateway, shared code, migration entry | `src/buddy/__init__.py`, `src/buddy/gateway/{__init__,app,errors,settings}.py`, `src/buddy/local_migrate.py`, `src/common/{__init__,database}.py` |
| Communication ports and outbox | `src/buddy/module_events/{__init__,ports,progress,postgres}.py` |
| Migration and local services | `alembic.ini`, `migrations/buddy/{env.py,script.py.mako,OWNERSHIP.md,versions/0001_foundation.py}`, `infrastructure/compose/{Dockerfile,compose.yml,uv-requirements.txt}`, `scripts/local_env.py` |
| Tests, runner, manifest, CI | `tests/{conftest,test_architecture,test_foundation}.py`, `scripts/run_gates.py`, `traceability/gates.schema.json`, `.github/workflows/ci.yml` |
| Docs and evidence | `README.md`, `START_HERE_V2.md`, `docs/architecture/07-ADR.md`, `docs/operations/P00-Local-Foundation.md`, `PHASE-LEDGER.md`, `evidence/P00-GATE.md`, `evidence/P00/P00-T01.json` through `P00-T09.json`, `evidence/P00/checkout-and-hosted-ci.json` |

## Gate decision

**BLOCKED pending owner sign-off.** All nine technical checkpoints passed, including the fresh Git checkout and hosted GitHub Actions. The remaining work is the owner's walkthrough and acceptance of P00 and ADRs A01–A23. P00 is the stopping point.
