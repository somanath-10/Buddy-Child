"""Exact-byte wire authentication for the closed local learner feed."""

from hmac import digest


def feed_signature(token: str, nonce: str, status: int, body: bytes) -> str:
    material = b"\0".join(
        (b"buddy-p09-feed-v2", nonce.encode("ascii"), str(status).encode("ascii"), body)
    )
    return digest(bytes.fromhex(token), material, "sha256").hex()
