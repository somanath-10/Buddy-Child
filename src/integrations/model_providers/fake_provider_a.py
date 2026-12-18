from buddy.model_gateway.ports import Completion, ModelRequest
from integrations.model_providers.fixtures import complete


class FakeProviderA:
    async def complete(self, request: ModelRequest) -> Completion:
        return complete(request, "a")
