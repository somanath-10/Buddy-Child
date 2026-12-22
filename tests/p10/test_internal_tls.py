"""Use private fixture certificates to exercise both authenticated transports."""

import asyncio
import json
import ssl
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from uuid import uuid4

import pytest
from p07.minio_fixture import _certs
from p10.test_shadow_worker import advice_for, context

from buddy.shadow_observer.client import AdviceClient, AdviceTlsRejected
from child_ai.ingestion.pull_worker import FeedClient, FeedUnavailable
from common.advice_auth import (
    AVAILABLE_HEADER,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    advice_signature,
    utc_time,
)
from common.experience import canonical
from common.feed_auth import feed_signature
from common.internal_tls import internal_tls_context


@pytest.mark.integration
@pytest.mark.gate("P09-T13")
@pytest.mark.gate("P10-T06")
def test_private_client_tls_verifies_trust_hostname_and_wire_signatures(tmp_path):
    now = datetime.now(UTC)
    request = context(f"context_{uuid4().hex}", now)
    token, key = "a" * 64, "b" * 64
    count: list[str] = []

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            count.append("feed")
            assert self.headers["Authorization"] == f"Bearer {token}"
            raw = b'{"synthetic":true}'
            nonce = self.headers["X-Buddy-Feed-Nonce"]
            self.reply(raw, {"X-Buddy-Feed-Signature": feed_signature(key, nonce, 200, raw)})

        def do_POST(self):
            count.append("advice")
            assert self.headers["Authorization"] == f"Bearer {token}"
            received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert received == request
            raw = canonical(advice_for(received, data_time=now))
            available = utc_time(now)
            nonce = self.headers[NONCE_HEADER]
            self.reply(
                raw,
                {
                    AVAILABLE_HEADER: available,
                    SIGNATURE_HEADER: advice_signature(key, nonce, 200, available, raw),
                },
            )

        def reply(self, raw, headers):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    def val(certs, ca_file, *, trusted):
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certs / "public.crt", certs / "private.key")
        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                feed = FeedClient("127.0.0.1", server.server_port, token, key, tls_ca_file=ca_file)
                advice = AdviceClient(
                    "127.0.0.1", server.server_port, token, key, tls_ca_file=ca_file
                )
                path = "/internal/v1/learning/streams?limit=5"
                if trusted:
                    assert feed.request("GET", path) == (200, b'{"synthetic":true}')
                    assert asyncio.run(advice.rank(request)).advice["mode"] == "L0"
                else:
                    with pytest.raises(FeedUnavailable, match="TLS verification failed"):
                        feed.request("GET", path)
                    # A trust failure is reported as invalid, not as a learner outage.
                    with pytest.raises(AdviceTlsRejected, match="ADVICE_TLS_REJECTED"):
                        asyncio.run(advice.rank(request))
            finally:
                server.shutdown()
                thread.join()

    trusted_dir, wrong_name_dir = tmp_path / "trusted", tmp_path / "wrong-host"
    ca, other_ca, wrong_name_ca = (tmp_path / name for name in ("ca.crt", "other.crt", "wrong.crt"))
    ca.write_text(_certs(trusted_dir, "127.0.0.1"))
    other_ca.write_text(_certs(tmp_path / "other", "127.0.0.1"))
    wrong_name_ca.write_text(_certs(wrong_name_dir, "127.0.0.2"))
    val(trusted_dir, str(ca), trusted=True)
    val(trusted_dir, str(other_ca), trusted=False)
    val(wrong_name_dir, str(wrong_name_ca), trusted=False)
    assert count == ["feed", "advice"], "failed TLS checks must never send an HTTP request"


@pytest.mark.unit
@pytest.mark.gate("P10-T06")
def test_bad_internal_ca_setting_fails_closed(tmp_path):
    assert internal_tls_context(None) is None
    ca_file = tmp_path / "ca.crt"
    ca_file.write_text(_certs(tmp_path / "certs", "127.0.0.1"))
    strict = internal_tls_context(str(ca_file))
    assert strict is not None and strict.check_hostname
    assert strict.verify_mode == ssl.CERT_REQUIRED
    assert strict.hostname_checks_common_name is False
    for invalid in ("", "relative.pem", str(tmp_path / "missing.crt")):
        with pytest.raises(ValueError, match="internal TLS CA"):
            internal_tls_context(invalid)
