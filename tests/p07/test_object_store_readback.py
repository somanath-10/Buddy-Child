"""A failed read-back after an encrypted PUT does not leave the unverified object behind."""

import secrets

import pytest
from pydantic import SecretBytes

from buddy.secrets import FixtureKeyRing, fixture_key_ref
from integrations.object_store import BlobError
from integrations.object_store.minio import EncryptedMinio

pytestmark = [pytest.mark.unit, pytest.mark.security]

_PATCH = b"--- a/fixture.py\n+++ b/fixture.py\n@@ -1 +1 @@\n-return 1\n+return 2\n"


class Bucket:
    def __init__(self, *, corrupt=False, fetch_fails=False, remove_fails=False):
        self.objects: dict[str, bytes] = {}
        self.corrupt, self.fetch_fails, self.remove_fails = corrupt, fetch_fails, remove_fails
        self.removed: list[str] = []

    def create(self, ref, envelope):
        self.objects[ref] = envelope

    def fetch(self, ref):
        if self.fetch_fails:
            raise BlobError("private storage unavailable")
        raw = self.objects[ref]
        return raw[:-1] + bytes([raw[-1] ^ 1]) if self.corrupt else raw

    def remove(self, ref):
        self.removed.append(ref)
        if self.remove_fails:
            raise BlobError("private storage unavailable")
        del self.objects[ref]


def store(bucket):
    key = SecretBytes(secrets.token_bytes(32))
    ref = fixture_key_ref(1, key)
    return EncryptedMinio(bucket, FixtureKeyRing(ref, {ref: key}))


@pytest.mark.gate("P07-T09")
@pytest.mark.parametrize("fault", ["corrupt", "fetch_fails"])
def test_failed_readback_removes_the_unverified_object(fault):
    bucket = Bucket(**{fault: True})
    with pytest.raises(BlobError):
        store(bucket).put("staged-key", _PATCH)
    assert bucket.removed == ["staged-key"] and bucket.objects == {}


@pytest.mark.gate("P07-T09")
def test_readback_error_is_kept_when_removal_also_fails():
    bucket = Bucket(corrupt=True, remove_fails=True)
    with pytest.raises(BlobError, match="authentication failed"):
        store(bucket).put("staged-key", _PATCH)
    assert bucket.removed == ["staged-key"] and list(bucket.objects) == ["staged-key"]


@pytest.mark.gate("P07-T09")
def test_verified_put_keeps_the_object():
    bucket = Bucket()
    evidence = store(bucket).put("staged-key", _PATCH)
    assert bucket.removed == [] and evidence.mode == "managed_key"
