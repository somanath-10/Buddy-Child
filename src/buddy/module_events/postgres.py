from uuid import UUID

from sqlalchemy import Connection, text

from buddy.module_events.ports import CommandKind, DurableCommand


class CommandConflict(ValueError):
    """The same logical ID was reused with different immutable fields."""


class PostgresCommandStore:
    def __init__(self, transaction: Connection) -> None:
        if not transaction.in_transaction():
            raise ValueError("an active caller-owned transaction is required")
        self._transaction = transaction

    def append(self, command: DurableCommand) -> DurableCommand:
        if not self._transaction.in_transaction():
            raise ValueError("an active caller-owned transaction is required")
        self._transaction.execute(
            text("""
                INSERT INTO workflow_bridge.command_outbox (id, kind, subject_ref)
                VALUES (:id, :kind, :subject_ref) ON CONFLICT (id) DO NOTHING
                """),
            {"id": command.id, "kind": command.kind.value, "subject_ref": command.subject_ref},
        )
        if self.get(command.id) != command:
            raise CommandConflict("logical command ID already binds a different command")
        return command

    def get(self, command_id: UUID) -> DurableCommand | None:
        row = self._transaction.execute(
            text("SELECT kind, subject_ref FROM workflow_bridge.command_outbox WHERE id = :id"),
            {"id": command_id},
        ).one_or_none()
        if row is None:
            return None
        return DurableCommand(
            id=command_id, kind=CommandKind(row.kind), subject_ref=row.subject_ref
        )
