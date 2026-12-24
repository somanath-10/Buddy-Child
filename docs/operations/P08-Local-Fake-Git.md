# P08 two separate approvals in the synthetic Git provider

P08 adds a **local fake provider only**. It can create one approved synthetic branch and then,
after separate authorization, one matching synthetic pull request. There is no live GitHub token,
network client, force update, deletion, merge, deployment, or issue mutation.

[OpenAPI snapshot](P08-OpenAPI.json) · [Exact action contract](../../contracts/action.schema.json) · [Outcome contract](../../contracts/verified-outcome.schema.json)

1. Run the P08 synthetic workflow tests with `make test-phase PHASE=P08`. They use the sealed source and P06 sandbox fixture, authenticated P07 artifacts, and private disposable PostgreSQL and Temporal. Ordinary development profiles do not enable synthetic Git publication.
2. Read the scoped goal's artifacts and verification refs. The original fixture source remains pinned by its 64-character Git SHA-256 identity. The fake provider base and child are actual 40-character Git SHA-1 object identities computed from trusted fixture bytes, not truncated hashes.
3. Preview the first action via `GET /goals/{id}/actions` and `GET /actions/{id}` with the authorized project. Check the exact operation, repo/branch, verified commit, artifact digest, deadline and policy version. Submit its own immutable approval with the hash and idempotency key. The simulator verifies the exact branch receipt before proposing a PR.
4. Review and authorize the PR separately. Its immutable action binds the reviewed branch and base, head SHA and exact text or text digest. Declining or cancelling after a verified branch preserves that known effect and produces a partial outcome; it never silently deletes or rewrites a branch.
5. Inspect `GET /goals/{id}/verification?project_id=…` for exact outcome and redacted receipt/evidence references. A lost response stays uncertain until independent read-back verifies the exact effect. Conflicting or moved targets do not retry blindly. Once the base has moved, read-back reports even a matching, verified branch as ambiguous and the goal goes to manual review; the owner keeps this strict rule rather than counting an exact recorded effect as success after a base move. A new supported revision requires a new exact approval.
6. Run `make test-regression THROUGH=P08` to rerun all earlier mandatory checks. Optional P08-T06 live GitHub smoke is **not run**. It needs separate authorization for an exact disposable repo and operations; no live adapter is enabled in this project run.

For future scope review, GitHub documents [installation-token scoping](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app), [create ref permissions](https://docs.github.com/en/rest/git/refs#create-a-reference), and [create pull request permissions](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request). A future live adapter must verify the live branch heads before and after; PR creation uses branch names, not a compare-and-swap on their commit hashes.
