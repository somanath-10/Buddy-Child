"""Exercise the reference TLS edge on a private disposable stack, not a pilot."""

import socket
import ssl
import time
from pathlib import Path
from uuid import uuid4

import httpx2
import jwt
import pytest
from conftest import ROOT, run
from p07.minio_fixture import _certs

from buddy.identity.tokens import issue_fixture_token


@pytest.mark.gate("P13-T01")
@pytest.mark.gate("P13-T08")
@pytest.mark.integration
@pytest.mark.security
def test_reference_tls_edge_accepts_only_scoped_bearer_and_pinned_ca(
    stack, tmp_path: Path, record_property
):
    compose, _ = stack
    name = "buddy-p13-tls-" + uuid4().hex[:12]
    project = compose[compose.index("-p") + 1]
    ephemeral_env = Path(compose[compose.index("--env-file") + 1]).read_text()
    signing = dict(line.split("=", 1) for line in ephemeral_env.splitlines() if "=" in line)[
        "BUDDY_FIXTURE_AUTH_KEY"
    ]
    credentials = tmp_path / "secrets"
    ca = _certs(credentials, "127.0.0.1")
    (credentials / "private.key").rename(credentials / "buddy_tls_key")
    (credentials / "public.crt").rename(credentials / "buddy_tls_certificate")
    # The edge runs as an unprivileged user; this disposable key is readable inside the copy.
    credentials.chmod(0o755)
    for item in credentials.iterdir():
        item.chmod(0o644)
    edge = run([*compose, "images", "-q", "edge"])
    assert edge
    run(
        [
            "docker",
            "create",
            "--name",
            name,
            "--network",
            f"{project}_ingress",
            "--publish",
            "127.0.0.1::8443",
            "--security-opt",
            "no-new-privileges",
            edge,
        ]
    )
    try:
        run(["docker", "network", "connect", f"{project}_gateway", name])
        run(["docker", "cp", str(credentials), f"{name}:/run/"])
        run(
            [
                "docker",
                "cp",
                str(ROOT / "infrastructure/proxy/pilot.conf.example"),
                f"{name}:/etc/nginx/conf.d/default.conf",
            ]
        )
        run(["docker", "start", name])
        endpoint = run(["docker", "port", name, "8443/tcp"])
        assert endpoint.startswith("127.0.0.1:")
        port = int(endpoint.rsplit(":", 1)[1])
        verified = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        verified.load_verify_locations(cadata=ca)
        verified.minimum_version = ssl.TLSVersion.TLSv1_2
        signed = issue_fixture_token(signing, "owner-a")
        claims = jwt.decode(signed, options={"verify_signature": False})
        claims["exp"] = 1
        expired = jwt.encode(claims, signing, algorithm="HS256")

        with httpx2.Client(
            base_url=f"https://{endpoint}", verify=verified, trust_env=False, timeout=2
        ) as client:
            limit = time.monotonic() + 12
            while True:
                try:
                    ready = client.get("/health/ready")
                    if ready.status_code == 200:
                        break
                except httpx2.ConnectError:
                    pass
                if time.monotonic() >= limit:
                    pytest.fail("disposable reference TLS edge did not become ready")
                time.sleep(0.1)
            assert ready.json() == {"status": "ok"}
            assert client.get("/api/v1/me").status_code == 401
            assert (
                client.get("/api/v1/me", headers={"Authorization": f"Bearer {expired}"}).status_code
                == 401
            )
            token = {"Authorization": f"Bearer {signed}"}
            own = client.get(
                "/api/v1/me",
                headers={
                    **token,
                    "X-Correlation-ID": "untrusted-correlation",
                    "X-Forwarded-Proto": "http",
                },
            )
            assert own.status_code == 200 and set(own.json()) == {"actor_id"}
            assert own.headers["x-correlation-id"] != "untrusted-correlation"
            assert own.headers["cache-control"] == "no-store"
            assert "set-cookie" not in own.headers
            bad_origin = client.get(
                "/api/v1/me", headers={**token, "Origin": "https://foreign.invalid"}
            )
            assert bad_origin.status_code == 403
            mutation = client.post(
                "/api/v1/goals",
                headers={"Cookie": f"session={signed}", "Idempotency-Key": "p13-cookie-only"},
                json={"project_id": str(uuid4()), "draft_id": str(uuid4()), "expected_version": 1},
            )
            assert mutation.status_code == 401
            assert client.get("/internal/v1/learning/streams", headers=token).status_code == 404

        negotiated = []
        for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            exact = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            exact.load_verify_locations(cadata=ca)
            exact.minimum_version = exact.maximum_version = version
            with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
                with exact.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                    negotiated.append(tls.version())
        assert negotiated == ["TLSv1.2", "TLSv1.3"]
        untrusted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                untrusted.wrap_socket(raw, server_hostname="127.0.0.1")
        with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                verified.wrap_socket(raw, server_hostname="not-the-fixture.invalid")
    finally:
        run(["docker", "rm", "--force", name])
    record_property("tls_versions", ", ".join(negotiated))
    record_property("cookie_without_owner_bearer_denied", True)
    record_property("untrusted_certificate_and_name_denied", True)
