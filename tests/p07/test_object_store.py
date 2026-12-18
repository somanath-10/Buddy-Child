"""Encrypted storage is a real gate. The in-memory fixture cannot satisfy it."""

import hashlib
import json
import secrets
import ssl
from contextlib import closing
from dataclasses import asdict, replace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p07.minio_fixture import private_bucket
from pydantic import SecretBytes

from buddy.secrets import FixtureKeyRing, SecretDenied, fixture_key_ref
from integrations.object_store import MAX_BYTES, BlobError, EncryptionEvidence, FixtureBlobStore
from integrations.object_store.minio import EncryptedMinio

pytestmark = [pytest.mark.integration, pytest.mark.security]

_PATCH = b"--- a/fixture.py\n+++ b/fixture.py\n@@ -1 +1 @@\n-return 1\n+return 2\n"
_REF = "fixture:" + hashlib.sha256(_PATCH).hexdigest()


@pytest.mark.gate("P07-T03")
@pytest.mark.gate("P07-T09")
def test_p07_t03_scoped_sessions_and_no_anonymous_access(encrypted_blobs, caplog, record_property):
    store = encrypted_blobs
    bucket = store.bucket
    evidence = store.put(_REF, _PATCH)
    for path in ("/buddy-evidence?list-type=2", f"/buddy-evidence/{_REF}"):
        with closing(bucket.endpoint.connect()) as connection:
            connection.request("GET", path)
            with connection.getresponse() as response:
                assert response.status == 403
    with pytest.raises(BlobError):
        replace(bucket, reader=bucket.writer)
    swapped = replace(bucket, reader=bucket.writer, writer=bucket.reader)
    with pytest.raises(BlobError, match="refused"):
        swapped.create("other", b"synthetic")
    with pytest.raises(BlobError, match="refused"):
        swapped.remove(_REF)
    with pytest.raises(BlobError, match="refused"):
        swapped.fetch(_REF)
    assert store.get(_REF, evidence) == _PATCH
    rendered = repr(store) + repr(evidence) + caplog.text
    for grant in (bucket.reader, bucket.writer):
        assert all(
            field.get_secret_value() not in rendered
            for field in (grant.access_id, grant.secret, grant.session)
        )
    record_property("anonymous_read_and_listing", "403")
    record_property("read_write_separation", "STS denies reversed capabilities")


@pytest.mark.gate("P07-T09")
def test_p07_t09_reader_only_view_over_tls(encrypted_blobs, monkeypatch, record_property):
    writer = encrypted_blobs
    evidence = writer.put(_REF, _PATCH)
    reader = writer.read_only()
    assert reader.bucket.reader is writer.bucket.reader
    assert reader.bucket.writer is None
    assert reader.get(_REF, evidence) == _PATCH

    def unexpected_connection(self):
        pytest.fail("reader-only mutation attempted to connect to MinIO")

    with monkeypatch.context() as patch:
        patch.setattr(type(reader.bucket.endpoint), "connect", unexpected_connection)
        with pytest.raises(BlobError, match="read-only"):
            reader.put("denied", _PATCH)
        with pytest.raises(BlobError, match="read-only"):
            reader.delete(_REF)
    assert writer.get(_REF, evidence) == _PATCH
    with pytest.raises(BlobError, match="refused"):
        writer.bucket.fetch("denied")
    record_property("reader_only", "authenticated TLS GET succeeds; no PUT or DELETE connection")


@pytest.mark.gate("P07-T09")
def test_p07_t09_authenticated_ciphertext_and_immutable_put(encrypted_blobs, record_property):
    store = encrypted_blobs
    evidence = store.put(_REF, _PATCH)
    assert evidence.mode == "managed_key"
    assert evidence.key_ref == store.keys.active
    assert evidence.sha256 == hashlib.sha256(_PATCH).hexdigest()
    wire = store.bucket.fetch(_REF)
    assert wire.startswith(b"Buddy\x01AES-256-GCM\0" + evidence.key_ref.encode() + b"\0")
    assert _PATCH not in wire
    assert store.get(_REF, evidence) == _PATCH
    with pytest.raises(BlobError):
        store.put(_REF, b"cannot overwrite")
    assert store.bucket.fetch(_REF) == wire
    with pytest.raises(BlobError):
        store.get(_REF, replace(evidence, sha256="0" * 64))
    store.bucket.create("substituted", wire)
    with pytest.raises(BlobError, match="authentication failed"):
        store.get("substituted", evidence)
    store.bucket.remove(_REF)
    store.bucket.create(_REF, wire[:-1] + bytes([wire[-1] ^ 1]))
    with pytest.raises(BlobError, match="authentication failed"):
        store.get(_REF, evidence)
    store.delete(_REF)
    store.delete(_REF)
    with pytest.raises(BlobError):
        store.get(_REF, evidence)
    record_property("backend", "MinIO RELEASE.2025-10-15T17-29-55Z over private CA TLS")
    record_property("at_rest", "application AES-256-GCM; inspected authenticated ciphertext")
    record_property("integrity", "substitution, duplicate PUT, digest mismatch and bit flip denied")


@pytest.mark.gate("P07-T09")
def test_p07_t09_no_downgrade_or_silent_key_substitution(encrypted_blobs, record_property):
    store = encrypted_blobs
    evidence = store.put(_REF, _PATCH)
    ref = evidence.key_ref
    for versions in ({}, {ref: SecretBytes(secrets.token_bytes(32))}, {ref: SecretBytes(b"x")}):
        denied = replace(store, keys=FixtureKeyRing(ref, versions))
        with pytest.raises(BlobError, match="key unavailable"):
            denied.get(_REF, evidence)
        with pytest.raises(BlobError, match="key unavailable"):
            denied.put("denied", _PATCH)
        with pytest.raises(BlobError):
            store.bucket.fetch("denied")
    for mode in ("", "disabled", "fixture_simulated"):
        with pytest.raises(BlobError):
            replace(store, mode=mode)
        with pytest.raises(BlobError):
            store.get(_REF, replace(evidence, mode=mode))
    with pytest.raises(BlobError):
        store.get(_REF, replace(evidence, key_ref=""))
    with pytest.raises(SecretDenied):
        store.keys.cipher("other.secret")
    fake = FixtureBlobStore()
    with pytest.raises(BlobError):
        store.get(_REF, fake.put(_REF, _PATCH))
    store.bucket.create("unencrypted", _PATCH)
    with pytest.raises(BlobError, match="encrypted object required"):
        store.get("unencrypted", evidence)
    with pytest.raises(BlobError):
        store.put("../invalid", _PATCH)
    with pytest.raises(BlobError):
        store.put("oversized", b"x" * (MAX_BYTES + 1))
    record_property(
        "fail_closed", "wrong or missing pinned key, disabled mode, simulated and plaintext denied"
    )


@pytest.mark.gate("P07-T09")
def test_p07_t09_tls_san_mismatch_denied_before_credentials():
    # The CN matches, but the IP SAN does not. The fixture cannot even provision a bucket.
    with pytest.raises(ssl.SSLCertVerificationError), private_bucket(san="127.0.0.2"):
        pytest.fail("wrong certificate accepted")


@pytest.mark.gate("P07-T09")
def test_p07_t09_restore_ciphertext_and_versioned_keys_in_fresh_store(record_property):
    # Separate custody: neither MinIO instance has any application key material.
    old = SecretBytes(secrets.token_bytes(32))
    new = SecretBytes(secrets.token_bytes(32))
    v1, v2 = fixture_key_ref(1, old), fixture_key_ref(2, new)
    with private_bucket() as source:
        first = EncryptedMinio(source, FixtureKeyRing(v1, {v1: old}))
        before = first.put(_REF, _PATCH)
        rotated = EncryptedMinio(source, FixtureKeyRing(v2, {v1: old, v2: new}))
        after = rotated.put("rotated", _PATCH)
        assert (before.key_ref, after.key_ref) == (v1, v2)
        assert rotated.get(_REF, before) == _PATCH
        backup = {
            ref: (json.dumps(asdict(proof)), source.fetch(ref))
            for ref, proof in ((_REF, before), ("rotated", after))
        }
        # Independent format and key check, not merely the adapter reading its own output.
        header = b"Buddy\x01AES-256-GCM\0" + v1.encode() + b"\0"
        envelope = backup[_REF][1]
        assert envelope.startswith(header)
        raw = envelope[len(header) :]
        aad = header + f"buddy-evidence/{_REF}\0managed_key\0{before.sha256}".encode()
        verified = AESGCM(old.get_secret_value()).decrypt(raw[:12], raw[12:], aad)
        assert verified == _PATCH
        old_endpoint = source.endpoint
    # The original MinIO process stopped and its entire home/data/certificate tree is gone.
    with private_bucket() as restored:
        assert restored.endpoint.ca_pem != old_endpoint.ca_pem
        no_trust = replace(
            restored, endpoint=replace(restored.endpoint, ca_pem=old_endpoint.ca_pem)
        )
        with pytest.raises(BlobError, match="unavailable"):
            no_trust.fetch(_REF)
        with pytest.raises(BlobError):
            restored.fetch(_REF)
        for ref, (_, ciphertext) in backup.items():
            restored.create(ref, ciphertext)
        current_only = EncryptedMinio(restored, FixtureKeyRing(v2, {v2: new}))
        with pytest.raises(BlobError, match="key unavailable"):
            current_only.get(_REF, before)
        client = EncryptedMinio(restored, FixtureKeyRing(v2, {v1: old, v2: new}))
        for ref, (metadata, wire) in backup.items():
            proof = EncryptionEvidence(**json.loads(metadata))
            assert restored.fetch(ref) == wire
            plaintext = client.get(ref, proof)
            assert plaintext == _PATCH
            assert hashlib.sha256(plaintext).hexdigest() == proof.sha256
    record_property(
        "recovery", "new MinIO process, independent TLS/data/STS, ciphertext and metadata restored"
    )
    record_property("key_versions_verified", 2)
    record_property("old_key_missing", "rejected")
