"""Issue short-lived synthetic local credentials and sign test deliveries."""

import argparse
import time
from pathlib import Path

from buddy.gateway.settings import Settings
from buddy.identity.tokens import issue_fixture_token
from buddy.inbox.contracts import MAX_BODY_BYTES
from integrations.ingress.signing import FIXTURE_SOURCES, fixture_signature
from integrations.ingress.webhook import PROVIDER


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="mode", required=True)
    token = subcommands.add_parser("token")
    token.add_argument("subject", choices=["owner-a", "owner-b"])
    webhook = subcommands.add_parser("webhook")
    webhook.add_argument("source", choices=FIXTURE_SOURCES.keys())
    args = parser.parse_args()
    settings = Settings()
    if (
        not settings.dev_fixtures
        or not settings.fixture_auth_key
        or not settings.fixture_ingress_key
    ):
        parser.error("explicit dev fixture configuration is required")
    if args.mode == "token":
        print(issue_fixture_token(settings.fixture_auth_key.get_secret_value(), args.subject))
    else:
        with Path("/dev/stdin").open("rb") as stdin:
            raw = stdin.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            parser.error("fixture exceeds the ingress limit")
        timestamp = str(int(time.time()))
        print(
            timestamp,
            fixture_signature(
                settings.fixture_ingress_key.get_secret_value(),
                PROVIDER,
                args.source,
                timestamp,
                raw,
            ),
        )


if __name__ == "__main__":
    main()
