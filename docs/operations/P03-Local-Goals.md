# P03 local goals and validated plans

P03 freezes an explicitly approved draft into a scoped goal and validates a deterministic fixture plan. It does not start a workflow, run tasks, edit a repository, or deploy anything.

[OpenAPI snapshot](P03-OpenAPI.json) · [Migration and grants](../../migrations/buddy/OWNERSHIP.md)

| Route | Request and result |
|---|---|
| POST `/api/v1/goals` | Owner bearer token, `Idempotency-Key`, and JSON with `project_id`, `draft_id`, `expected_version`. Returns HTTP 202 and `goal_id`. |
| GET `/api/v1/goals?project_id=…` | Scope-filtered cursor page. |
| GET `/api/v1/goals/{goal_id}?project_id=…` | Frozen draft version and digest, scope, and current goal state. |
| POST `/api/v1/goals/{goal_id}/plan?project_id=…` | Validates and stores one deterministic fixture revision for a COMMITTED goal (otherwise HTTP 409 `PLAN_GOAL_STATE`). Repeated requests read the stored revision. A transient model outage returns HTTP 503 with the gateway code and stores nothing. |
| GET `/api/v1/goals/{goal_id}/tasks?project_id=…` | Plan hash, revision and its task projection. No launch. |

## Owner walkthrough

1. Use the [P02 walkthrough](P02-Local-Conversation.md) to produce a fixture draft for `demo`. A goal requires a DRAFT, not CLARIFY. Planning accepts only mapped synthetic targets and registered fixture criteria.
2. Commit the draft with its reported version. Submit the same payload and key twice; both responses must contain the same goal ID. The same key with a different payload yields HTTP 409. Owner B must see 404 for A's goal. Once committed, the draft reads COMMITTED and cannot be patched.
3. Explicitly request its plan. Expect VALIDATED, revision 1, a stable hash, and tasks with a valid dependency order. The task list is a plan preview, not a scheduler. The fixture has no execution authority.
4. The gate suite exercises rejected malformed DAGs (including a required task that depends on an optional one, `PLAN_OPTIONAL_DEPENDENCY`), stale versions, protected or out-of-scope proposals, unsupported criteria, disabled capabilities, registry/strategy pins, and zero workflow command side effects. Use `make test-phase PHASE=P03` and `make test-regression THROUGH=P03`.
5. Stop the isolated demo with Compose down without deleting its volume. The migration preserves the audit and frozen goal history; do not force a destructive downgrade.
