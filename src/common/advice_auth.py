"""Private fixture transport constants and exact-byte advice response signature."""

from datetime import UTC, datetime
from hmac import digest

ADVICE_PATH = "/internal/v1/advice/rank"
ADVICE_PORT = 8080
MAX_ADVICE_REQUEST = 2048
MAX_ADVICE_RESPONSE = 16384
ADVICE_TIMEOUT = 0.3
AVAILABLE_HEADER = "x-buddy-advice-available-at"
NONCE_HEADER = "x-buddy-advice-nonce"
SIGNATURE_HEADER = "x-buddy-advice-signature"


def advice_signature(
    signing_key: str, nonce: str, status: int, available_at: str, body: bytes
) -> str:
    """HMAC with the response-signing key, which is never the bearer token."""
    material = b"\0".join(
        (
            b"buddy-p10-advice-v2",
            nonce.encode("ascii"),
            str(status).encode("ascii"),
            available_at.encode("ascii"),
            body,
        )
    )
    return digest(bytes.fromhex(signing_key), material, "sha256").hex()


def utc_time(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("invalid advice time")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc_time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if utc_time(stamp) != value:
        raise ValueError("invalid advice time")
    return stamp
