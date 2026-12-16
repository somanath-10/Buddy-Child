# Local Coder Studio

A local coding workbench for the M4 / 16 GB Mac. React renders the workbench, FastAPI owns the control plane, and a separate Python core runs the Ollama tool loop. Every model request and tool action requires a fresh human approval.

## Start

Supported platform: **macOS** (shell isolation requires `sandbox-exec`). Install **Node.js 24**, **Python 3.12–3.14**, **uv**, and **Ollama** first. Linux and Windows shell execution is intentionally refused.

After cloning this repository, install the locked dependencies and build the client:

```sh
./scripts/setup
```

The model weights are not committed to GitHub. With Ollama running, install the model and its configured alias once:

```sh
ollama pull huihui_ai/qwen3.5-abliterated:9b
ollama create local-coder -f models/Modelfile
```

The model download is approximately 6.6 GB. The alias reuses those weight files. On the already configured Mac, these steps are complete. Start Studio from this directory:

```sh
./scripts/start
```

Open **http://127.0.0.1:8787**. Paste the session token printed in the terminal. Enter a project path, a task, and an appropriate verification command. Each proposed action appears in the permission panel. Approve it once, or deny it to stop the run.

You can also double-click **Start Studio.command**. The terminal CLI remains available:

```sh
./coder ask "Explain optimistic locking"
./coder run --repo /absolute/path/to/project \
  --task "Fix the failing tests" --verify "npm test"
```

The installed model is `local-coder`, an alias for `huihui_ai/qwen3.5-abliterated:9b`. It uses Q4_K_M weights and a 16,384-token context. Keep Ollama running. The model uses native Metal acceleration; it does not run inside Docker.

## Project layout

```text
local-coder-studio/
├── client/                     React + TypeScript + Vite
│   ├── src/api/                Typed transport and generated OpenAPI types
│   ├── src/components/         Permission UI
│   ├── src/App.tsx             Workbench and run history
│   └── package-lock.json       Reproducible frontend dependencies
├── server/
│   ├── src/local_coder/
│   │   ├── api/                Versioned routes, auth, request/response schemas
│   │   ├── services/           Run lifecycle and browser approval coordination
│   │   ├── repositories/       SQLite persistence
│   │   ├── core/               Engine, workspace, files, Ollama, approval boundary
│   │   ├── app.py              Application composition
│   │   ├── main.py             Loopback server entry point
│   │   └── cli.py              Terminal client adapter
│   ├── tests/                  Core, API, persistence and permission tests
│   └── uv.lock                 Reproducible backend dependencies
├── openapi/openapi.json        Generated OpenAPI 3.1 contract
├── docs/                       Architecture, permission model and operations
├── examples/                   Small intentionally broken coding exercises
├── scripts/                    Setup, start, contract generation and checks
└── .runtime/                   Ignored local state, tokens and isolated runs
```

## Development

```sh
./scripts/setup                 # Reproduce dependencies and build the client
make dev-client                 # Optional Vite development client on port 5173
make format                     # Format Python and fix supported lint issues
make check                      # Lint, tests, OpenAPI generation and client build
```

Python dependencies are confined to `server/.venv`; JavaScript dependencies are confined to `client/node_modules`. No global package upgrades are required. `server/uv.lock` and `client/package-lock.json` are checked-in lockfiles. The generated TypeScript API models come from `openapi/openapi.json`.

## Data and permissions

- Original repositories are copied before edits. Changes remain isolated until a verified patch is separately approved for application.
- Existing dependencies are linked read-only. Secret `.env` files, Git internals, and source symlinks are excluded from the copied project.
- Denying any action stops the run. Approvals are single-use and never interpreted from model text.
- The browser needs a local session token. Shell workers cannot read the token/control database or contact the approval API, even when task networking is enabled.
- SQLite is used for this application's state. Existing MongoDB and Redis containers, credentials, databases, networks, and volumes are not modified.
- Any earlier standalone harness and its run history remain separate from this repository.

## API and design

- [Architecture](docs/architecture.md)
- [Permission boundary](docs/permissions.md)
- [Operations and recovery](docs/operations.md)
- [API conventions](docs/api.md)
- [OpenAPI contract](openapi/openapi.json)
- Interactive API documentation: **http://127.0.0.1:8787/docs**

This is a single-user local application. One worker avoids loading multiple model contexts on a 16 GB machine. A passing verification command is evidence for those checks, not a guarantee of correctness for every possible input.

## GitHub checks

The included macOS GitHub Actions workflow installs locked dependencies and runs `make check` on pushes and pull requests. It uses mocked model responses, so CI does not download model weights or need an Ollama server. Runtime tokens, databases, run transcripts, personal screenshots, dependency directories, and local validation records are ignored by Git. The `examples` folders are intentionally broken agent exercises and are excluded from normal pytest discovery.
