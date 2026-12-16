# Project instructions

Keep the dependency direction `client → API → services → core/repositories`. The core must remain independent of FastAPI and the client. Public request/response types belong in `server/src/local_coder/api/schemas.py`.

Preserve mandatory human approval before every model request and tool action. Never add auto-approval flags, model-text approval parsing, silent retries after denial, or a client-to-Ollama execution path. Keep model subprocesses isolated from original repositories, baselines, the approval terminal, and `.runtime/control`. Control port 8787 must remain blocked even when task networking is allowed.

Do not modify the existing MongoDB or Redis services to run this application. Do not delete project data or any earlier standalone harness. Runtime state belongs in `.runtime/`, which is ignored by source control.

Run `make check` after changes. Regenerate contracts with `make openapi` when API schemas change; do not hand-edit generated TypeScript types or the exported OpenAPI document. Format Python with Ruff and client/docs with Prettier. Add meaningful regression coverage when changing approval, isolation, verification, or apply behavior.
