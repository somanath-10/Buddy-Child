"""Build only the sealed synthetic objects, in memory. No Git executable or checkout."""

from dataclasses import dataclass
from hashlib import sha1, sha256

from common.runtime_fixture import INPUT_BYTES, OUTPUT_BYTES, PATCH_BYTES
from common.runtime_fixture import PATCH_DIGEST as PATCH_DIGEST
from integrations.github.read_adapter import COMMIT_SHA as SOURCE_SHA256
from integrations.github.read_adapter import sealed_export

__all__ = ["SOURCE_SHA256", "BASE_SHA", "COMMIT_SHA", "PATCH_DIGEST", "GitCommit", "build_commit"]

BASE_SHA = "df57df3cd64ab46a1a3507ad0b58cf18271a6944"
COMMIT_SHA = "300ff5b01625425a54e0c2bc7d1571aa7ba884b2"
_PERSON = b"Synthetic <fixture@example.invalid> 0 +0000"


@dataclass(frozen=True, slots=True)
class GitCommit:
    source_sha256: str
    base_sha: str
    commit_sha: str
    artifact_sha256: str


def _oid(kind: bytes, payload: bytes) -> bytes:
    # Git SHA-1 compatibility identifiers; authorization and artifact digests use SHA-256.
    encoded = kind + b" " + str(len(payload)).encode("ascii") + b"\0" + payload
    return sha1(encoded, usedforsecurity=False).digest()


def _commit(files: dict[str, bytes], parent: str | None = None) -> str:
    tree = b"".join(
        b"100644 " + name.encode("ascii") + b"\0" + _oid(b"blob", content)
        for name, content in sorted(files.items())
    )
    data = b"tree " + _oid(b"tree", tree).hex().encode("ascii") + b"\n"
    if parent is not None:
        data += b"parent " + parent.encode("ascii") + b"\n"
    data += b"author " + _PERSON + b"\ncommitter " + _PERSON + b"\n\n"
    data += b"Synthetic calc fixture\n" if parent is None else b"Fix synthetic addition\n"
    return _oid(b"commit", data).hex()


def build_commit(source_sha256: str, patch: bytes) -> GitCommit:
    """Bind the verified one-hunk diff to the P07 source, never untrusted patch instructions."""
    if (
        type(source_sha256) is not str
        or source_sha256 != SOURCE_SHA256
        or type(patch) is not bytes
        or patch != PATCH_BYTES
        or sha256(patch).hexdigest() != PATCH_DIGEST
    ):
        raise ValueError("GIT_FIXTURE_PIN_MISMATCH")
    files = sealed_export()
    base = _commit(files)
    # This is deliberately not a general patch interpreter. Only the exact sealed hunk exists.
    _, _, _, context, before, after = patch.splitlines(keepends=True)
    if files["calc.py"] != INPUT_BYTES or context[1:] + before[1:] != files["calc.py"]:
        raise ValueError("GIT_FIXTURE_PARENT_MISMATCH")
    files["calc.py"] = context[1:] + after[1:]
    child = _commit(files, base)
    if files["calc.py"] != OUTPUT_BYTES or (base, child) != (BASE_SHA, COMMIT_SHA):
        raise ValueError("GIT_FIXTURE_OBJECT_MISMATCH")
    return GitCommit(source_sha256, base, child, PATCH_DIGEST)
