from typing import Literal

from integrations.ingress.ports import FixtureMessage, SignedFixtureIngress

PROVIDER = "fake-webhook"


class WebhookMessage(FixtureMessage):
    event_type: Literal["webhook.message"]


class WebhookIngress(SignedFixtureIngress):
    def __init__(self, key: str) -> None:
        super().__init__(key, PROVIDER, "webhook", WebhookMessage)
