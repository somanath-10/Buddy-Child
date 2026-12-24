# P00 local foundation

P00 serves GET `/health/live` and GET `/health/ready`. Both return `{"status":"ok"}` with HTTP 200 when healthy. Readiness returns a typed HTTP 503 during a database outage. Each response has server-generated request and correlation IDs. The database check has a two-second application deadline, a one-second PostgreSQL statement timeout, and a two-connection pool with zero overflow.

Generate the current gateway OpenAPI document with `uv run --locked python -c 'import json; from buddy.gateway.app import create_app; print(json.dumps(create_app().openapi(), indent=2))'`. The two health routes are the foundation smoke checks; later phases add scoped API routes.

## Commands

| Make command | Direct equivalent |
|---|---|
| `make bootstrap` | `uv sync --locked` |
| `make local-env` | `uv run --locked python scripts/local_env.py "$BUDDY_P00_FILE"` |
| `make dev-up` | `docker compose -f infrastructure/compose/compose.yml --env-file "$BUDDY_P00_FILE" up --build --wait --wait-timeout 100` |
| `make dev-down` | `docker compose -f infrastructure/compose/compose.yml --env-file "$BUDDY_P00_FILE" down` |
| `make migrate` | Run Compose `up -d --wait db`, then `run --build --rm migrate` with the same file and environment arguments |
| `make lint` | Checks Ruff lint and formatting against the source, migrations, tests and active scripts selected in the [Makefile](../../Makefile) |
| `make typecheck` | `uv run --locked mypy` |
| `make test-unit`, `test-integration`, `test-contract`, `test-security` | `uv run --locked pytest -q --require-no-skips -m unit` (or `integration`, `contract`, `security`) |
| `make test-gate GATE=P00-T01` | `uv run --locked python scripts/run_gates.py gate P00-T01` |
| `make test-phase PHASE=P00` | `uv run --locked python scripts/run_gates.py phase P00` |
| `make test-regression THROUGH=P00` | `uv run --locked python scripts/run_gates.py regression P00` |
| `make check-package` | `uv run --locked python scripts/check_package.py` |
| `make check THROUGH=P00` | Lint, typing, handbook validation, the Buddy Guard tests, and all mandatory tests through P00; without `THROUGH=P00` the current default is P13 |
| `make ci-portable` | Locked bootstrap followed by `make check THROUGH=P11`; `make ci` instead uses the full default |

For the direct Compose commands, set `BUDDY_P00_FILE="$HOME/.local/state/buddy-child-ai/p00/local.env"`. Run `make local-env` before the first direct Compose command. Use a separate project name and port if running two stacks. Keep each persistent volume with its original credential file.

Gateway configuration comes from trusted environment variables. `.env.example` lists placeholders and is not auto-loaded. P00 permits dev and test with fake mode and disabled optional capabilities. Pilot fails closed. The two local database passwords are generated on first setup and injected into their respective service environments. Treat Docker engine access and effective Compose configuration as privileged. The dev stack uses a local HTTP health port on loopback. The test PostgreSQL process also uses a randomly assigned loopback port with a generated password and a separate database name per SQL integration case.

## Evidence and ownership

Every gate test has a `gate("Pnn-Txx")` mark. The runner validates the manifest, selects the tests, and writes per-ID JSON to `evidence/.run/`. Missing selections, skipped tests, and failed tests give a nonzero result. Use `--output-dir` to write a reviewed evidence export. The gate report contains manual and hosted CI status separately from the pytest results. [Migration ownership](../../migrations/buddy/OWNERSHIP.md) and [P00 gate report](../../evidence/P00-GATE.md).
