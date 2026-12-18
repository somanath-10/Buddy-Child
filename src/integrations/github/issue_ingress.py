"""Internal poll port. No public body, sender identity, attachment download or webhook."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from integrations.github.read_adapter import GitReadAdapter
from integrations.ingress.ports import VerifiedDelivery


class IssueIngress:
    @staticmethod
    async def poll(
        conn: AsyncConnection, *, project_id: UUID, repo_id: str, issue_number: int
    ) -> VerifiedDelivery:
        broker = await GitReadAdapter.for_project(conn, project_id)
        issue = broker.get_issue(repo_id, issue_number)
        return VerifiedDelivery(
            provider="fixture-github",
            channel="issue",
            project_key=broker.repo_id,
            message=issue.message(),
        )
