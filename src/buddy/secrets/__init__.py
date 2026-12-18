"""Trusted storage-only capabilities. No default key, global resolver or ambient fallback."""

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretBytes, SecretStr


class SecretDenied(Exception):
    """The specified key or capability cannot be attested."""


@dataclass(frozen=True, slots=True, repr=False)
class StorageSession:
    """Short-lived STS credential. Keep granting credentials outside the application."""

    access_id: SecretStr
    secret: SecretStr
    session: SecretStr

    def __post_init__(self) -> None:
        for field in (self.access_id, self.secret, self.session):
            if not isinstance(field, SecretStr) or not re.fullmatch(
                r"[!-~]{1,8192}", field.get_secret_value()
            ):
                raise SecretDenied("invalid storage session")


class ArtifactKeys(Protocol):
    """Resolves only authenticated-encryption handles for this artifact store."""

    @property
    def active(self) -> str: ...

    def cipher(self, key_ref: str) -> AESGCM: ...


def fixture_key_ref(version: int, key: SecretBytes) -> str:
    """Pin both a monotonic version and a fingerprint of a random 256-bit fixture key."""
    if type(version) is not int or not 1 <= version <= 999_999_999:
        raise SecretDenied("invalid key version")
    if not isinstance(key, SecretBytes) or len(key) != 32:
        raise SecretDenied("invalid key")
    return f"fixture.aes256gcm.v{version}." + hashlib.sha256(key.get_secret_value()).hexdigest()


class FixtureKeyRing:
    """Explicitly provisioned, in-memory keys for disposable test stores, not a pilot KMS."""

    def __init__(self, active: str, versions: Mapping[str, SecretBytes]) -> None:
        self._active = active
        self._versions = dict(versions)

    @property
    def active(self) -> str:
        return self._active

    def cipher(self, key_ref: str) -> AESGCM:
        match = (
            re.fullmatch(r"fixture\.aes256gcm\.v([1-9][0-9]{0,8})\.[0-9a-f]{64}", key_ref)
            if type(key_ref) is str
            else None
        )
        if not match or key_ref not in self._versions:
            raise SecretDenied("key unavailable")
        key = self._versions[key_ref]
        if not hmac.compare_digest(key_ref, fixture_key_ref(int(match[1]), key)):
            raise SecretDenied("key identity mismatch")
        return AESGCM(key.get_secret_value())
