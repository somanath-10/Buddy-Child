"""Export the current local fixture API contract without serving HTTP or connecting to a DB."""

import json
from secrets import token_hex
from typing import Any

from pydantic import SecretStr

from buddy.gateway.app import create_app
from buddy.gateway.settings import Settings
from common.database import DatabaseSettings


def current_fixture_openapi() -> dict[str, Any]:
    settings = Settings(
        env="test",
        dev_fixtures=True,
        fake_adapters=True,
        protected_writes=False,
        learner_l0=False,
        researcher=False,
        comms=False,
        optional_integrations=False,
        fixture_auth_key=SecretStr(token_hex(32)),
        fixture_ingress_key=SecretStr(token_hex(32)),
    )
    database = DatabaseSettings(
        host="127.0.0.1", port=5432, user="buddy_gateway", name="schema_only", password=None
    )
    return create_app(settings, database).openapi()


if __name__ == "__main__":
    print(json.dumps(current_fixture_openapi(), indent=2, sort_keys=True))
