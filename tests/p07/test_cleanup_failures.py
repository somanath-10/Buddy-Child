"""One undeletable object neither hides the others nor starves them."""

import asyncio

import pytest
from test_artifacts import age, catalog, scope_of, worker

from buddy.artifact_service import ArtifactUnavailable
from buddy.artifact_service.retention import CleanupIncomplete
from integrations.object_store import BlobError, FixtureBlobStore

pytestmark = [pytest.mark.integration, pytest.mark.gate("P07-T06")]


class Refusing(FixtureBlobStore):
    refused = frozenset()

    def delete(self, storage_ref):
        if storage_ref in self.refused:
            raise BlobError()
        super().delete(storage_ref)


def test_cleanup_continues_past_failures_and_reports_them(artifact_database):
    db = artifact_database
    owner = scope_of(db)
    store = Refusing()
    query, _ = catalog(owner)

    async def run():
        async with worker(db, store) as service:
            first = [await service.register_catalog(owner, query) for _ in range(4)]
            age(db, *first)
            store.refused = frozenset(list(store.objects)[:1])
            with pytest.raises(CleanupIncomplete) as incomplete:
                await service.cleanup(owner)
            assert isinstance(incomplete.value, ArtifactUnavailable)
            assert (incomplete.value.removed, incomplete.value.failed) == (3, 1)

            # With room for only one attempt, new work still comes before the stuck object.
            later = await service.register_catalog(owner, query)
            age(db, later)
            assert await service.cleanup(owner, limit=1) == 1
            with pytest.raises(CleanupIncomplete):
                await service.cleanup(owner, limit=1)
            store.refused = frozenset()
            assert await service.cleanup(owner) == 1
            assert not store.objects and await service.cleanup(owner) == 0

    asyncio.run(run())
