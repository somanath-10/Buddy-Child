"""P07: private disposable MinIO with application-layer authenticated encryption.

The object body (including the versioned key reference) is independently checked
on upload and every download. This is not a claim about MinIO server-side SSE.
Only signed, bounded S3 requests to the test server on IPv4 loopback are allowed.
"""

import hashlib
import os
import re
import ssl
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from minio.credentials.credentials import Credentials
from minio.helpers import DictType
from minio.signer import sign_v4_s3
from minio.time import to_amz_date

from buddy.secrets import ArtifactKeys, SecretDenied, StorageSession
from integrations.object_store import MAX_BYTES, BlobError, EncryptionEvidence, digest, validate_ref

_BUCKET = "buddy-evidence"
_MAGIC = b"Buddy\x01AES-256-GCM\0"
_NONCE = 12
_TAG = 16
_MAX_WIRE = len(_MAGIC) + 100 + 1 + _NONCE + MAX_BYTES + _TAG


@dataclass(frozen=True, slots=True)
class LocalEndpoint:
    port: int
    ca_pem: str

    def connect(self) -> HTTPSConnection:
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise BlobError("invalid local storage port")
        if not isinstance(self.ca_pem, str) or self.ca_pem.count("BEGIN CERTIFICATE") != 1:
            raise BlobError("missing fixture CA")
        # No platform CA fallback, environment proxies, fingerprint-only or CN-only matching.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.hostname_checks_common_name = False
        context.load_verify_locations(cadata=self.ca_pem)
        return HTTPSConnection("127.0.0.1", self.port, timeout=5, context=context)


@dataclass(frozen=True, slots=True)
class PrivateBucket:
    endpoint: LocalEndpoint
    reader: StorageSession
    writer: StorageSession | None = None

    def __post_init__(self) -> None:
        if self.writer is not None and self.reader.access_id == self.writer.access_id:
            raise BlobError("distinct reader and writer required")

    def _request(self, method: str, storage_ref: str, content: bytes = b"") -> bytes:
        validate_ref(storage_ref)
        if method not in {"GET", "PUT", "DELETE"} or len(content) > _MAX_WIRE:
            raise BlobError("invalid object operation")
        session = self.reader if method == "GET" else self.writer
        if session is None:
            raise BlobError("storage is read-only")
        path = f"/{_BUCKET}/{quote(storage_ref, safe='')}"
        host = f"127.0.0.1:{self.endpoint.port}"
        now = datetime.now(UTC)
        checksum = hashlib.sha256(content).hexdigest()
        headers: DictType = {
            "Host": host,
            "X-Amz-Date": to_amz_date(now),
            "X-Amz-Content-Sha256": checksum,
            "X-Amz-Security-Token": session.session.get_secret_value(),
        }
        if method == "PUT":
            headers["If-None-Match"] = "*"
        sign_v4_s3(
            method=method,
            url=urlsplit(f"https://{host}{path}"),
            region="us-east-1",
            headers=headers,
            credentials=Credentials(
                session.access_id.get_secret_value(),
                session.secret.get_secret_value(),
                session.session.get_secret_value(),
            ),
            content_sha256=checksum,
            date=now,
        )
        try:
            with closing(self.endpoint.connect()) as connection:
                connection.request(method, path, content, {k: str(v) for k, v in headers.items()})
                with connection.getresponse() as response:
                    if response.status != (204 if method == "DELETE" else 200):
                        raise BlobError("private storage refused operation")
                    if method != "GET":
                        return b""
                    length = response.length
                    if length is None or not 1 <= length <= _MAX_WIRE:
                        raise BlobError("invalid object length")
                    data = response.read(length)
                    if len(data) != length:
                        raise BlobError("incomplete object")
                    return data
        except (HTTPException, OSError, ValueError):
            raise BlobError("private storage unavailable") from None

    def fetch(self, storage_ref: str) -> bytes:
        return self._request("GET", storage_ref)

    def create(self, storage_ref: str, envelope: bytes) -> None:
        self._request("PUT", storage_ref, envelope)

    def remove(self, storage_ref: str) -> None:
        self._request("DELETE", storage_ref)


def _prefix(evidence: EncryptionEvidence) -> bytes:
    validate_ref(evidence.key_ref)
    if (
        evidence.mode != "managed_key"
        or type(evidence.sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", evidence.sha256)
    ):
        raise BlobError("missing encryption evidence")
    return _MAGIC + evidence.key_ref.encode("ascii") + b"\0"


def _binding(storage_ref: str, evidence: EncryptionEvidence) -> bytes:
    validate_ref(storage_ref)
    return _prefix(evidence) + (
        f"{_BUCKET}/{storage_ref}\0{evidence.mode}\0{evidence.sha256}"
    ).encode("ascii")


@dataclass(frozen=True, slots=True)
class EncryptedMinio:
    bucket: PrivateBucket
    keys: ArtifactKeys
    mode: str = "managed_key"

    def __post_init__(self) -> None:
        if self.mode != "managed_key":
            raise BlobError("encryption required")

    def read_only(self) -> "EncryptedMinio":
        """Give a trusted reader no access to the worker storage write session."""
        bucket = PrivateBucket(self.bucket.endpoint, self.bucket.reader)
        return EncryptedMinio(bucket, self.keys)

    def _cipher(self, key_ref: str) -> AESGCM:
        try:
            return self.keys.cipher(key_ref)
        except SecretDenied:
            raise BlobError("artifact key unavailable") from None

    def put(self, storage_ref: str, content: bytes) -> EncryptionEvidence:
        evidence = EncryptionEvidence(self.mode, self.keys.active, digest(content))
        binding = _binding(storage_ref, evidence)
        nonce = os.urandom(_NONCE)
        ciphertext = self._cipher(evidence.key_ref).encrypt(nonce, content, binding)
        self.bucket.create(storage_ref, _prefix(evidence) + nonce + ciphertext)
        # Never publish successful metadata on write ACK alone.
        try:
            self.get(storage_ref, evidence)
        except BlobError:
            # The immutable key is never reused, so an unverified object only takes
            # space: remove it now. If removal also fails, the staged-row janitor
            # still owns the key; the read-back failure is what the caller sees.
            try:
                self.bucket.remove(storage_ref)
            except BlobError:
                pass
            raise
        return evidence

    def get(self, storage_ref: str, evidence: EncryptionEvidence) -> bytes:
        binding = _binding(storage_ref, evidence)
        cipher = self._cipher(evidence.key_ref)
        raw = self.bucket.fetch(storage_ref)
        prefix = _prefix(evidence)
        offset = len(prefix) + _NONCE
        if not raw.startswith(prefix) or not 1 <= len(raw) - offset - _TAG <= MAX_BYTES:
            raise BlobError("encrypted object required")
        try:
            content = cipher.decrypt(raw[len(prefix) : offset], raw[offset:], binding)
        except InvalidTag:
            raise BlobError("artifact authentication failed") from None
        if digest(content) != evidence.sha256:
            raise BlobError("artifact digest mismatch")
        return content

    def delete(self, storage_ref: str) -> None:
        self.bucket.remove(storage_ref)
