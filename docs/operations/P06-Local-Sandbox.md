# P06 local synthetic sandbox runtime

P06 is for a fixed, owned Python fixture only. It is not a general shell, a tool for attacking systems, or a hostile-code containment guarantee. Normal Buddy review and publication fixtures keep their earlier behavior. The sandbox path requires an explicit synthetic optimization criterion and an explicitly configured trusted host-side worker.

[Run specification](../../contracts/run-spec.schema.json) · [Result contract](../../contracts/run-result.schema.json) · [Catalog request](../../contracts/catalog-request.schema.json)

Catalog tests inject a project-scoped offline broker via `read_catalog(broker.read, request)`. Success returns verified references, size, digest and provenance; `metadata_ref` points to the pinned `text/plain` content type and untrusted description. Denials raise `CatalogDenied` without returning bytes. The standard patch fixture fetches no dependencies, installs nothing and activates no catalog tools.

## Verify the phase

1. Use the local Docker engine and the project’s locked Python environment. Use only the bundled disposable fixture and small pinned sandbox image. The launcher runs on the trusted host; the sandbox has no engine socket, host mounts, credentials, arbitrary commands, public or private network access, or database identity.
2. Run `make test-phase PHASE=P06`. The phase runner selects the exact P06 checkpoints. Run `make test-regression THROUGH=P06` afterward. Read the emitted gate evidence and the independent baseline/post-test results rather than treating an agent report as a pass.
3. The real workflow walkthrough uses disposable PostgreSQL and Temporal and a trusted test worker with the fixed sandbox launcher injected. The draft explicitly requests only `tests_pass` against the synthetic fixture. The Builder receives the closed edit/test operations; the Reviewer receives read-only evidence. Authority stays in Tasks, and the result is checked against the immutable spec hash, attempt fence, and approved image/input/strategy.
4. The physical checks inspect actual container isolation and exercise harmless synthetic fixtures. Tool and catalog checks verify that disallowed requests fail without any external lookup, install, dynamic activation, or upload. Task cancellation and timeouts clean up only the matching owned fixture container. Stale reports cannot become verified results.

Keep the production runtime disabled. Real public repositories, uncontrolled code, arbitrary network, and stronger isolation requirements are outside this local phase. Do not use a successful fixture test as evidence for running hostile third-party code.
