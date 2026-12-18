from typing import Literal

from integrations.ingress.ports import FixtureMessage, SignedFixtureIngress

PROVIDER = "fake-messaging"


class MessagingMessage(FixtureMessage):
    event_type: Literal["messaging.received"]


class MessagingIngress(SignedFixtureIngress):
    def __init__(self, key: str) -> None:
        super().__init__(key, PROVIDER, "messaging", MessagingMessage)
