"""Authorized local checkpoint creation and immutable encrypted prefix replay."""

import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import Connection
from pydantic import SecretBytes

from common.experience import canonical, validate_entry
from common.strict_json import decode_json

_MAGIC = b"BUDDY-LEARNING-ARCHIVE-v1\x00"
_NONCE_BYTES = 12
_TAG_BYTES = 16
MAX_ARCHIVE_EVENTS = 10_000
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ArchiveReceipt:
    stream: str
    through: int
    prefix_digest: str
    blob_digest: str
    approval_id: UUID


def _scope(stream: str, through: int, approval_id: UUID) -> bytes:
    if (
        not re.fullmatch(r"stream_[0-9a-f]{32}", stream)
        or type(through) is not int
        or not 1 <= through <= MAX_ARCHIVE_EVENTS
        or not isinstance(approval_id, UUID)
        or not approval_id.int
    ):
        raise ValueError("INVALID_CHECKPOINT_SCOPE")
    return canonical([stream, through, str(approval_id)])


def _cipher(key: SecretBytes) -> AESGCM:
    material = key.get_secret_value()
    if len(material) != 32:
        raise ValueError("INVALID_ARCHIVE_KEY")
    return AESGCM(material)


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise ValueError("ARCHIVE_DIRECTORY_NOT_PRIVATE")
        yield fd
    finally:
        os.close(fd)


def read_private(path: Path) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with (
        _directory(path) as directory,
        os.fdopen(os.open(path.name, flags, dir_fd=directory), "rb") as fh,
    ):
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise ValueError("ARCHIVE_FILE_NOT_PRIVATE")
        data = fh.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("ARCHIVE_TOO_LARGE")
    return data


def _write_new(path: Path, data: bytes) -> None:
    # A failed write leaves the DB floor unchanged; no backup is overwritten.
    # The bytes are made durable under a private temporary name first and only then
    # hard-linked to the final name. A link never replaces an existing name, and an
    # interrupted write can no longer leave a partial archive that blocks retries.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    temporary = f".{path.name}.{os.urandom(8).hex()}.partial"
    with _directory(path) as directory:
        fd = os.open(temporary, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.link(
                temporary,
                path.name,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )
        finally:
            os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)


def _unseal(blob: bytes, aad: bytes, key: SecretBytes) -> bytes:
    offset = len(_MAGIC)
    if (
        not blob.startswith(_MAGIC)
        or len(blob) < offset + _NONCE_BYTES + _TAG_BYTES
        or len(blob) > MAX_ARCHIVE_BYTES
    ):
        raise ValueError("INVALID_ARCHIVE")
    try:
        return _cipher(key).decrypt(
            blob[offset : offset + _NONCE_BYTES], blob[offset + _NONCE_BYTES :], _MAGIC + aad
        )
    except InvalidTag:
        raise ValueError("INVALID_ARCHIVE_AUTHENTICATION") from None


def _events(prefix: bytes, receipt: ArchiveReceipt) -> tuple[dict[str, Any], ...]:
    if sha256(prefix).hexdigest() != receipt.prefix_digest:
        raise ValueError("ARCHIVE_PREFIX_MISMATCH")
    encoded = prefix.split(b"\n")
    if len(encoded) != receipt.through:
        raise ValueError("ARCHIVE_SEQUENCE_MISMATCH")
    events = []
    seen: set[str] = set()
    for seq, raw in enumerate(encoded, start=1):
        event = decode_json(raw)
        entry = validate_entry({"seq": seq, "event": event, "digest": sha256(raw).hexdigest()})
        if canonical(event) != raw or entry["event"]["stream_id"] != receipt.stream:
            raise ValueError("ARCHIVE_SCOPE_MISMATCH")
        event_id = entry["event"]["event_id"]
        if event_id in seen:
            raise ValueError("ARCHIVE_ID_COLLISION")
        seen.add(event_id)
        events.append(entry)
    return tuple(events)


def open_archive(
    receipt: ArchiveReceipt, *, key: SecretBytes, path: Path
) -> tuple[dict[str, Any], ...]:
    """Just the reviewed immutable receipt and file suffice for offline replay."""
    aad = _scope(receipt.stream, receipt.through, receipt.approval_id)
    blob = read_private(path)
    if sha256(blob).hexdigest() != receipt.blob_digest:
        raise ValueError("ARCHIVE_BLOB_MISMATCH")
    return _events(_unseal(blob, aad, key), receipt)


def checkpoint(
    conn: Connection[Any],
    stream: str,
    through: int,
    *,
    key: SecretBytes,
    path: Path,
    approval_id: UUID,
) -> ArchiveReceipt:
    """Verify durable readback before atomically recording the approved replay floor."""
    aad = _scope(stream, through, approval_id)
    # Commit the short DB read before doing any storage I/O. The prefix is
    # immutable; commit_checkpoint locks and checks the ACK/floor and hashes again.
    if not conn.autocommit:
        raise ValueError("ARCHIVE_REQUIRES_DEDICATED_CONNECTION")
    with conn.transaction():
        rows = conn.execute(
            "SELECT * FROM learning.archivable_prefix(%s,%s)", (stream, through)
        ).fetchall()
    if len(rows) != through:
        raise ValueError("ARCHIVE_SEQUENCE_MISMATCH")
    parts = []
    size = len(_MAGIC) + _NONCE_BYTES + _TAG_BYTES + through - 1
    for seq, (actual, encoded, digest) in enumerate(rows, 1):
        raw = encoded.encode("utf-8")
        size += len(raw)
        if size > MAX_ARCHIVE_BYTES:
            raise ValueError("ARCHIVE_TOO_LARGE")
        if seq != actual or sha256(raw).hexdigest() != digest:
            raise ValueError("ARCHIVE_SEQUENCE_MISMATCH")
        parts.append(raw)
    prefix = b"\n".join(parts)
    prefix_digest = sha256(prefix).hexdigest()
    # The destination is deterministic per approved run. Repeated calls verify
    # the existing bytes; a different or interrupted file is never overwritten.
    try:
        nonce = os.urandom(_NONCE_BYTES)
        encrypted = _cipher(key).encrypt(nonce, prefix, _MAGIC + aad)
        _write_new(path, _MAGIC + nonce + encrypted)
    except FileExistsError:
        pass
    receipt = ArchiveReceipt(
        stream, through, prefix_digest, sha256(read_private(path)).hexdigest(), approval_id
    )
    open_archive(receipt, key=key, path=path)
    with conn.transaction():
        conn.execute(
            "SELECT learning.commit_checkpoint(%s,%s,%s,%s,%s)",
            (stream, through, prefix_digest, receipt.blob_digest, approval_id),
        )
    return receipt


def restore_receipt(conn: Connection[Any], stream: str, through: int) -> ArchiveReceipt:
    row = conn.execute(
        """
        SELECT prefix_digest,blob_digest,approval_id FROM learning.archive_checkpoints
        WHERE stream_id=%s AND through_seq=%s
        """,
        (stream, through),
    ).fetchone()
    if row is None:
        raise ValueError("CHECKPOINT_MISSING")
    return ArchiveReceipt(stream, through, row[0], row[1], row[2])
