"""P07 real local backend. No external service, credentials, trust store or persistent volume."""

import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID
from minio.credentials.credentials import Credentials
from minio.helpers import DictType
from minio.signer import sign_v4_s3, sign_v4_sts
from minio.time import to_amz_date
from pydantic import SecretBytes, SecretStr

from buddy.secrets import FixtureKeyRing, StorageSession, fixture_key_ref
from integrations.object_store.minio import EncryptedMinio, LocalEndpoint, PrivateBucket

_RELEASE = "RELEASE.2025-10-15T17-29-55Z"


def _certs(directory: Path, san: str) -> str:
    directory.mkdir(mode=0o700)
    ca = ec.generate_private_key(ec.SECP256R1())
    server = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Buddy fixture CA")])
    now = datetime.now(UTC)
    base = (
        x509.CertificateBuilder()
        .issuer_name(issuer)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
    )
    ca_cert = (
        base.subject_name(issuer)
        .serial_number(x509.random_serial_number())
        .public_key(ca.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca, hashes.SHA256())
    )
    leaf = (
        base.subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")]))
        .serial_number(x509.random_serial_number())
        .public_key(server.public_key())
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(san))]), critical=False
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca, hashes.SHA256())
    )
    secret = directory / "private.key"
    secret.touch(mode=0o600, exist_ok=False)
    secret.write_bytes(
        server.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (directory / "public.crt").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    return ca_cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _bootstrap(endpoint: LocalEndpoint, admin: Credentials, actions: list[str]) -> bytes:
    """Create exactly one bucket or grant one short-lived, object-only STS session."""
    method, path = ("POST", "/") if actions else ("PUT", "/buddy-evidence")
    host = f"127.0.0.1:{endpoint.port}"
    now = datetime.now(UTC)
    headers: DictType = {"Host": host, "X-Amz-Date": to_amz_date(now)}
    body = b""
    if actions:
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {"Effect": "Allow", "Action": actions, "Resource": "arn:aws:s3:::buddy-evidence/*"}
            ],
        }
        body = urlencode(
            {
                "Action": "AssumeRole",
                "Version": "2011-06-15",
                "DurationSeconds": "900",
                "Policy": json.dumps(policy),
            }
        ).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        headers["X-Amz-Content-Sha256"] = hashlib.sha256(body).hexdigest()
    sign = sign_v4_sts if actions else sign_v4_s3
    sign(
        method=method,
        url=urlsplit(f"https://{host}{path}"),
        region="us-east-1",
        headers=headers,
        credentials=admin,
        content_sha256=hashlib.sha256(body).hexdigest(),
        date=now,
    )
    # Health readiness can precede the fresh server accepting its first bucket PUT.
    # Retry only that disposable, idempotent write on explicit transient 503.
    for attempt in range(12 if not actions else 1):
        with closing(endpoint.connect()) as conn:
            conn.request(method, path, body, {k: str(v) for k, v in headers.items()})
            with conn.getresponse() as response:
                if response.status == 200:
                    return response.read(16384)
                if actions or response.status != 503 or attempt == 11:
                    raise RuntimeError(f"fixture initialization refused ({response.status})")
        time.sleep(0.25)
    raise AssertionError("fixture initialization exhausted without a result")


def _grant(endpoint: LocalEndpoint, admin: Credentials, *actions: str) -> StorageSession:
    data = _bootstrap(endpoint, admin, list(actions))
    if b"<!" in data:
        raise RuntimeError("invalid fixture session response")
    xml = ElementTree.fromstring(data)

    def field(tag: str) -> SecretStr:
        return SecretStr(xml.findtext(f".//{{*}}Credentials/{{*}}{tag}") or "")

    return StorageSession(field("AccessKeyId"), field("SecretAccessKey"), field("SessionToken"))


def _ports() -> tuple[int, int]:
    with socket.socket() as api, socket.socket() as console:
        api.bind(("127.0.0.1", 0))
        console.bind(("127.0.0.1", 0))
        return api.getsockname()[1], console.getsockname()[1]


@contextmanager
def _server(home: Path, san: str) -> Iterator[tuple[LocalEndpoint, Credentials]]:
    binary = shutil.which("minio")
    if not binary:
        pytest.fail(f"required disposable MinIO {_RELEASE} not installed")
    env = {"HOME": str(home), "TMPDIR": str(home), "MINIO_UPDATE": "off", "MINIO_BROWSER": "off"}
    version = subprocess.check_output([binary, "--version"], env=env, cwd=home, timeout=10)
    if _RELEASE.encode() not in version.split():
        pytest.fail(f"required MinIO release: {_RELEASE}")
    api, console = _ports()
    certs = home / "certs"
    endpoint = LocalEndpoint(api, _certs(certs, san))
    admin = Credentials(secrets.token_hex(10), secrets.token_hex(24))
    with subprocess.Popen(
        [
            binary,
            "server",
            "--quiet",
            "--certs-dir",
            str(certs),
            "--address",
            f"127.0.0.1:{api}",
            "--console-address",
            f"127.0.0.1:{console}",
            str(home / "data"),
        ],
        env={**env, "MINIO_ROOT_USER": admin.access_key, "MINIO_ROOT_PASSWORD": admin.secret_key},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=home,
    ) as process:
        try:
            deadline = time.monotonic() + 20
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with closing(endpoint.connect()) as connection:
                        connection.request("GET", "/minio/health/ready")
                        with connection.getresponse() as response:
                            if response.status == 200:
                                break
                except ConnectionRefusedError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("isolated MinIO failed to start")
            yield endpoint, admin
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


@contextmanager
def private_bucket(*, san: str = "127.0.0.1") -> Iterator[PrivateBucket]:
    with (
        tempfile.TemporaryDirectory(prefix="buddy-p07-") as tmp,
        _server(Path(tmp), san) as (ep, admin),
    ):
        _bootstrap(ep, admin, [])
        reader = _grant(ep, admin, "s3:GetObject")
        writer = _grant(ep, admin, "s3:PutObject", "s3:DeleteObject")
        yield PrivateBucket(ep, reader, writer)


@pytest.fixture
def encrypted_blobs() -> Iterator[EncryptedMinio]:
    with private_bucket() as bucket:
        key = SecretBytes(secrets.token_bytes(32))
        ref = fixture_key_ref(1, key)
        yield EncryptedMinio(bucket, FixtureKeyRing(ref, {ref: key}))
