# Architecture

## Components and dependency direction

```mermaid
flowchart LR
    User[Human] --> UI[React client]
    UI -->|Bearer token / versioned HTTP| API[FastAPI routes]
    API --> Service[Run service]
    Service --> Store[(SQLite control state)]
    Service --> Gate[Human approval broker]
    Service --> Core[Agent core]
    Core -->|After approval| Ollama[Local Ollama / Metal]
    Core -->|After approval| Tools[File tools and sandboxed shell]
    Tools --> Copy[Isolated workspace]
    Gate -->|Pending action| UI
```

The client contains presentation and typed HTTP transport. It never contacts Ollama or executes tools. Routes validate requests, authenticate callers, and delegate to services. Services manage lifecycle and concurrency. Repositories persist state. The core contains no FastAPI or React dependency and supports a terminal adapter as well as the browser adapter.

## Request and approval lifecycle

```mermaid
sequenceDiagram
    participant H as Human / client
    participant A as API
    participant W as Single worker
    participant D as SQLite
    participant M as Ollama
    H->>A: Create task
    A->>D: Persist queued run
    A->>W: Schedule run
    W->>D: Persist pending setup approval
    H->>A: Approve exact action + one-time challenge
    A->>D: Atomically consume challenge
    W->>W: Copy project into isolated workspace
    W->>D: Persist model-request approval
    H->>A: Approve model request
    W->>M: Local inference
    M-->>W: Proposed tool action
    W->>D: Persist exact tool action approval
    H->>A: Approve or deny
    Note over H,W: Every action repeats this boundary; denial stops the run
```

## State and persistence

Run states include `queued`, `running`, `waiting_approval`, `verified`, `completed_unverified`, `verification_failed`, `permission_denied`, `interrupted`, `error`, and `applied`. The application also uses `cancelling` and `applying` during transitions.

SQLite tables are `runs`, `events`, and `approvals`. An approval records an immutable action description, exact argument JSON, a random challenge, and its decision. Decision updates are conditional on both a matching challenge and pending state; replay returns HTTP 409. Event sequence numbers support polling with an `after` cursor. Responses return at most 500 events per request.

Startup invalidates pending approvals and marks active runs interrupted. It never resumes work or grants an old approval automatically. Run artifacts include the original baseline, copied workspace, exact pending model request, command logs, changes, and verification results.

## Isolation and resource use

Only one run or apply operation is active at a time. Ollama remains outside the Python process and uses the installed local model. The worker runs blocking model requests and commands off the API request thread. Shell subprocesses write only to their isolated workspace and private scratch paths. Baselines, source projects, server code, and control state are outside those writable paths.

The browser uses authenticated polling instead of maintaining a streaming connection. This is deliberately simple for a single user, works during approval pauses, and supports server restart recovery through persisted history. Cancelling prevents new actions; an already-approved model call or shell command may finish before cancellation becomes visible. Shell commands have explicit timeouts and spawned process groups are terminated after completion.

## Contract ownership

Pydantic request/response models and FastAPI routes are the contract source. `scripts/export_openapi.py` generates `openapi/openapi.json`; `openapi-typescript` generates the client's types. Tests compare the committed contract with the running app schema to catch drift.
