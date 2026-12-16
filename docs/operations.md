# Operations

## Local startup

Run `./scripts/start` from the project folder, then open `http://127.0.0.1:8787`. Paste the token printed in the terminal. Ollama should be running with the `local-coder` alias installed. Starting the server does not run inference or access a project automatically.

For a clean installation on this Mac, run `./scripts/setup`. It uses `uv` and npm with lockfiles, regenerates the API contract and TypeScript types, and builds the client. The Python package supports Python 3.12–3.14 and shell isolation currently requires macOS.

## Working with a project

Choose one project directory, not your home directory or filesystem root. Enter a concrete task and verification command. Source snapshots default to a 512 MiB limit. `node_modules`, `.venv`, common generated caches, Git internals, and secret `.env` files are excluded. Existing dependencies are linked read-only. Projects needing omitted external symlinked source trees require a self-contained checkout.

An example task is available under `examples/python-debug`. Use `python3 -m unittest -v` as verification and ask the agent to fix `merge_intervals` without modifying its tests. Each proposed action requires your decision. A verified run can request application of its patch; inspect the patch before approving the separate apply operation. Concurrent edits to the original cause application to fail instead of overwriting them. Prior versions are saved in `apply-backup/`.

## State, backups, and recovery

- `.runtime/control/` contains the token, SQLite database, and terminal approval log.
- `.runtime/runs/` contains copied workspaces, original baselines, transcripts, command logs, and patches.
- Neither directory is included in source control.
- Any earlier standalone harness remains outside this repository.

Use **Deny & stop** to reject an action. Use **Stop run** to cancel further work. Stopping the server invalidates outstanding approvals on the next startup; interrupted work is never resumed automatically. Already-approved commands are bounded by timeout. Retain run artifacts while reviewing or recovering a patch.

To rotate the local session token, stop Studio, remove only `.runtime/control/session.token`, and restart. Existing browser connections must reconnect with the new token. Keep the server on its fixed loopback port; worker isolation depends on that control-plane address.

## Quality checks

`make check` runs Python lint/format checks, core/API/permission tests, OpenAPI export, TypeScript generation and the client production build. `make format` formats the Python code. Frontend formatting is controlled by Prettier and `.editorconfig`. The model is not contacted by unit/integration tests; injected test responses verify the control loop without bypassing actual human approvals in production.
