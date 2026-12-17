# P00 migration ownership

| Relation | Logical writer | PostgreSQL owner | Runtime grants | Foreign keys |
|---|---|---|---|---|
| `public.alembic_version` | Alembic | Local bootstrap administrator | None | None |
| `workflow_bridge.command_outbox` | Workflow Bridge via `PostgresCommandStore.append` | `buddy_workflow_bridge_owner` (NOLOGIN) | `buddy_workflow_bridge` has SELECT and INSERT | None. Opaque subject references precede their domain schemas. |

| Local identity | Operational database authority |
|---|---|
| Bootstrap administrator | Provisioning and migrations only. Credential reaches DB and migration process. |
| Gateway | LOGIN and CONNECT for its health probe. No access to outbox or migration history. |
| Workflow Bridge | NOLOGIN grant role. P00 exercises it using an explicit test role switch. No relay or workflow process consumes it at P00. |
| Executor, runtime, sandbox, learner | NOLOGIN, no operational CONNECT or object grants. Their processes and credential issuance are future phase work. |

Module boundaries in the trusted monolith use narrow owner ports, code review, and import checks. They share a process and therefore do not establish hostile process isolation. Doc 11 remains the source for future record families. Editing or dropping the P00 schema would erase durable evidence and is excluded from routine rollback.
