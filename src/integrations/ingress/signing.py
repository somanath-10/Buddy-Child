import hashlib
import hmac
import re
from datetime import UTC, datetime

SIGNATURE_WINDOW = 300

# Fixture accounts are trusted configuration. Incoming account claims must match a
# locally configured route and carry that route's signature.
FIXTURE_SOURCES = {"account-a": "demo-a", "account-b": "demo-b"}


class IngressRejected(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code


def fixture_signature(key: str, provider: str, source: str, timestamp: str, raw: bytes) -> str:
    scoped_key = hmac.digest(key.encode(), f"buddy-p01:{provider}:{source}".encode(), "sha256")
    return (
        "sha256="
        + hmac.new(scoped_key, timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    )


def verify_fixture(
    key: str,
    provider: str,
    source: str,
    timestamp: str,
    raw: bytes,
    signature: str,
    now: datetime,
) -> str:
    project_key = FIXTURE_SOURCES.get(source)
    if project_key is None:
        raise IngressRejected(403, "UNMAPPED_SOURCE")
    if (
        re.fullmatch(r"[0-9]{1,12}", timestamp) is None
        or abs(int(now.astimezone(UTC).timestamp()) - int(timestamp)) > SIGNATURE_WINDOW
    ):
        raise IngressRejected(401, "STALE_DELIVERY")
    if re.fullmatch(r"sha256=[0-9a-f]{64}", signature) is None or not hmac.compare_digest(
        fixture_signature(key, provider, source, timestamp, raw), signature
    ):
        raise IngressRejected(401, "INVALID_SIGNATURE")
    return project_key
