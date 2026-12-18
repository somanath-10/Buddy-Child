"""Internal, synchronous artifact storage port. Never expose it to the sandbox."""

import hashlib
import re
from dataclasses import dataclass
from threading import Lock
from typing import Protocol

MAX_BYTES = 1 << 20


class BlobError(Exception):
    """Missing, inaccessible or unverifiable object. Keep provider responses private."""


@dataclass(frozen=True, slots=True)
class EncryptionEvidence:
    mode: str
    key_ref: str
    sha256: str


class BlobStore(Protocol):
    @property
    def mode(self) -> str: ...

    def put(self, storage_ref: str, content: bytes) -> EncryptionEvidence: ...

    def get(self, storage_ref: str, evidence: EncryptionEvidence) -> bytes: ...

    def delete(self, storage_ref: str) -> None: ...


def validate_ref(value: str) -> None:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", value):
        raise BlobError("invalid object reference")


def digest(content: bytes) -> str:
    if type(content) is not bytes or not 1 <= len(content) <= MAX_BYTES:
        raise BlobError("invalid object size or type")
    return hashlib.sha256(content).hexdigest()


class FixtureBlobStore:
    """Plaintext synthetic data only. This never attests actual encryption."""

    mode = "fixture_simulated"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self._lock = Lock()

    def put(self, storage_ref: str, content: bytes) -> EncryptionEvidence:
        validate_ref(storage_ref)
        evidence = EncryptionEvidence(self.mode, "fixture.simulated", digest(content))
        with self._lock:
            if storage_ref in self.objects:
                raise BlobError("object exists")
            self.objects[storage_ref] = content
        return evidence

    def get(self, storage_ref: str, evidence: EncryptionEvidence) -> bytes:
        validate_ref(storage_ref)
        with self._lock:
            content = self.objects.get(storage_ref)
        if content is None or evidence != EncryptionEvidence(
            self.mode, "fixture.simulated", digest(content)
        ):
            raise BlobError("object unavailable")
        return content

    def delete(self, storage_ref: str) -> None:
        validate_ref(storage_ref)
        with self._lock:
            self.objects.pop(storage_ref, None)
