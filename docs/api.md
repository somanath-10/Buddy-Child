# API conventions

Base URL: `http://127.0.0.1:8787/api/v1`.

`GET /health` is public metadata and does not contact Ollama. Every run, approval, and artifact endpoint requires `Authorization: Bearer <local-session-token>`. The full machine-readable contract is `openapi/openapi.json`; interactive documentation is served at `/docs`.

| Method | Path                         | Purpose                                              |
| ------ | ---------------------------- | ---------------------------------------------------- |
| GET    | `/health`                    | Server version and permission policy                 |
| GET    | `/runs`                      | Recent persisted run history                         |
| POST   | `/runs`                      | Queue one coding task; approval is still required    |
| GET    | `/runs/{id}?after=0`         | Status, events after a cursor, and pending approval  |
| POST   | `/runs/{id}/cancel`          | Cancel further actions                               |
| GET    | `/runs/{id}/patch`           | Review generated patch and changed file list         |
| GET    | `/runs/{id}/request-preview` | Inspect the exact proposed model request             |
| POST   | `/runs/{id}/apply`           | Request a separate apply approval for a verified run |
| POST   | `/approvals/{id}/decision`   | Consume a challenge and decide one action            |

Creation returns 202. Invalid tokens return 401. Unknown resources return 404. Concurrent runs, unavailable artifacts, and stale/replayed approvals return 409. Invalid input returns 422. Untrusted browser origins return 403. Validation models reject unknown input fields.

Example task request:

```json
{
  "project_path": "/absolute/path/to/project",
  "task": "Fix the failing tests without changing expected behavior",
  "verify_command": "npm test",
  "allow_network": false,
  "max_steps": 80,
  "max_minutes": 60
}
```

Example decision request:

```json
{
  "challenge": "the-specific-pending-approval-challenge",
  "decision": "approve"
}
```

The challenge is bound to one immutable approval record. There is no bulk decision endpoint. Server-generated OpenAPI and generated TypeScript types are regenerated together with `make openapi`.
