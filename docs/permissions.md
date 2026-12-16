# Permission model

Every task setup, model request, file tool, plan update, shell command, finish submission, verification command, and apply operation requires an individual approval. No environment variable, model phrase, remembered decision, or command-line option grants blanket access.

## Browser boundary

1. The worker persists the exact proposed action and its arguments with a fresh random challenge.
2. The authenticated client displays those arguments as text, never executable HTML.
3. The human clicks **Approve this action** or **Deny & stop**.
4. The API atomically consumes that pending challenge. Replays, stale requests, and incorrect challenges fail.
5. The worker performs only the approved action. Denial terminates the run before subsequent tools from the same response can execute.

Model requests have an inspectable preview containing the actual message history and tools. There is no client-side auto-approve path. The client keeps its bearer token in memory, not local storage. The server binds to `127.0.0.1:8787`; untrusted hosts and origins are rejected. API responses containing control data are not cached.

## Worker boundary

The trusted server selects the approval implementation through a context-local gate. Model subprocesses have no inherited server token or arbitrary host environment. macOS sandbox rules deny control-state reads, approval-terminal access, Apple Events, writes outside the isolated workspace, and connections to control port 8787. The control-port denial remains in force when general task network access is enabled.

The control token and SQLite files live in `.runtime/control/`, outside all model-writable directories. Model text is never parsed as an approval. Source symlinks and credentials are not copied into the workspace. Existing dependency links are read-only to subprocesses.

## Terminal boundary

The CLI asks on `/dev/tty` and requires the unique `approve XXXXXXXX` phrase displayed for that action. Piped stdin and model output cannot provide it. Missing terminals and an inability to record the decision fail closed.

## Scope

Approving a shell command approves that exact command's execution within its sandbox. Commands can internally spawn programs, so review code and arguments before approving them. This is a local software and operating-system boundary, not a claim of immunity to all OS vulnerabilities. The trusted human can always modify their own installed code; the model cannot modify this harness through its workspace tools.

Existing MongoDB and Redis services are not needed by the application and are not modified. If you explicitly enable task networking and approve tests that use a database, supply test-service credentials rather than a production connection string.
