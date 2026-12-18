# P13: Recovering unavailable model capacity

This is a local model-gateway recovery check, not authorization to enable a live provider.

## What recovers

Before admitting a model call, PostgreSQL marks outstanding reservations at least 120
seconds old as `usage_unknown`. Expiry uses the database clock and allows a margin above
both the 30-second maximum provider attempt and the 60-second maximum gateway attempt
window. Recovery runs inside the same serialized admission transaction as the global
capacity and scope-budget checks. No background job, caller action, or live network
request is needed. When idle, old rows remain pending until the next admission.

Recovery releases only the capacity slot. The original reservation is still charged
against its project and scope budget; no tokens or confirmed cost are invented. It does
not replay a call, retry a workflow, or make an old response usable. Once expired or
recovered, a late settlement cannot overwrite the ledger or return a successful result.
A newly denied request still commits the conservative recovery of old rows.

## Verification and rollout

Run `pytest --require-no-skips tests/p13/test_budget_failure_contract.py` with the
isolated PostgreSQL fixture. The cases cover ordinary cancellation, an inconclusive
provider timeout, a true database transaction rollback on settlement, late responses,
and expired admission before a model call. Tests age only isolated synthetic rows;
operators should not edit timestamps or refund unknown costs manually.

Alembic revision `0017_model_usage_pending` adds a partial index for open reservations.
It grants no new database privileges. If rolling back the app, leave the index in place
or remove it with the index-only downgrade; do not delete ledger rows. Older application
binaries do not apply expiry fencing, so do not mix old and new replicas during the
transition. Measure index-build impact on the target staging dataset before rollout.

The existing fleet dashboard's reserved series tracks pending capacity, not cumulative
unknown billing. The usage ledger remains authoritative for budget decisions. A live
provider's server-side execution/refund after client cancellation is unverified and is
not implied by local slot recovery. Before enabling a live adapter, verify provider-side
deadlines, cancellation behavior, cost bounds and budget enforcement independently.
