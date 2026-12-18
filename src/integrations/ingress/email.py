from typing import Literal

from integrations.ingress.ports import FixtureMessage, SignedFixtureIngress

PROVIDER = "fake-email"


class EmailMessage(FixtureMessage):
    event_type: Literal["email.received"]


class EmailIngress(SignedFixtureIngress):
    def __init__(self, key: str) -> None:
        super().__init__(key, PROVIDER, "email", EmailMessage)
