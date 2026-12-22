"""Exact-byte wire authentication for the closed local learner feed.

Each private link has two independent secrets: the bearer token the client sends
in every request, and a response-signing key that is never sent on the wire.
Anyone who observes or holds only the bearer token cannot forge a signed reply.
"""

import re
from hmac import compare_digest, digest

_HEX_SECRET = re.compile(r"[0-9a-f]{64}")


def require_link_secrets(token: str, signing_key: str) -> None:
    """Both secrets are 32-byte hex values and must not be the same value."""
    if (
        not _HEX_SECRET.fullmatch(token)
        or not _HEX_SECRET.fullmatch(signing_key)
        or compare_digest(token, signing_key)
    ):
        raise ValueError("separate private link bearer token and signing key required")


def feed_signature(signing_key: str, nonce: str, status: int, body: bytes) -> str:
    material = b"\0".join(
        (b"buddy-p09-feed-v2", nonce.encode("ascii"), str(status).encode("ascii"), body)
    )
    return digest(bytes.fromhex(signing_key), material, "sha256").hex()
