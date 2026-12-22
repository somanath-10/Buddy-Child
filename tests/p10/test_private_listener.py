"""Optional listener TLS for the private feed and advice services, and their probes."""

import os
import socket
import subprocess
import sys
import time

import pytest
from p07.minio_fixture import _certs

from common.private_listener import listener_tls_files, probe, reach

APP = "from fastapi import FastAPI\n\ndef create():\n    return FastAPI()\n"


def _port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _serve(tmp_path, port, env):
    (tmp_path / "tiny_listener_app.py").write_text(APP)
    command = [sys.executable, "-m", "common.private_listener", "serve", "tiny_listener_app:create"]
    return subprocess.Popen(
        [*command, "--port", str(port), "--tls-env", "PROBE"],
        env={**os.environ, "PYTHONPATH": str(tmp_path), **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait(port, *, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if reach([f"127.0.0.1:{port}"], timeout=0.5):
            return
        time.sleep(0.1)
    pytest.fail("listener did not start")


@pytest.mark.unit
@pytest.mark.gate("P09-T13")
def test_listener_tls_configuration_is_all_or_nothing():
    assert listener_tls_files("PROBE", {}) is None
    both = {"PROBE_TLS_CERT_FILE": "/run/tls/cert.pem", "PROBE_TLS_KEY_FILE": "/run/tls/key.pem"}
    assert listener_tls_files("PROBE", both) == ("/run/tls/cert.pem", "/run/tls/key.pem")
    for broken in (
        {"PROBE_TLS_CERT_FILE": "/run/tls/cert.pem"},
        {"PROBE_TLS_KEY_FILE": "/run/tls/key.pem"},
        {**both, "PROBE_TLS_KEY_FILE": "key.pem"},
    ):
        with pytest.raises(ValueError):
            listener_tls_files("PROBE", broken)
    with pytest.raises(ValueError):
        listener_tls_files("lower", {})
    assert not reach(["no-port"]) and not reach(["127.0.0.1:0"])


@pytest.mark.integration
@pytest.mark.gate("P09-T13")
def test_listener_serves_plain_or_tls_and_probe_pins_its_certificate(tmp_path, monkeypatch):
    certs, other = tmp_path / "certs", tmp_path / "other"
    _certs(certs, "127.0.0.1")
    _certs(other, "127.0.0.1")
    tls = {
        "PROBE_TLS_CERT_FILE": str(certs / "public.crt"),
        "PROBE_TLS_KEY_FILE": str(certs / "private.key"),
    }
    for env in ({}, tls):
        port = _port()
        server = _serve(tmp_path, port, env)
        try:
            _wait(port)
            for name in tls:
                monkeypatch.delenv(name, raising=False)
            for name, value in env.items():
                monkeypatch.setenv(name, value)
            assert probe(port, "PROBE")
            if env:
                # Plain HTTP and a different certificate both fail the TLS listener's probe.
                monkeypatch.delenv("PROBE_TLS_CERT_FILE")
                monkeypatch.delenv("PROBE_TLS_KEY_FILE")
                assert not probe(port, "PROBE")
                monkeypatch.setenv("PROBE_TLS_CERT_FILE", str(other / "public.crt"))
                monkeypatch.setenv("PROBE_TLS_KEY_FILE", str(other / "private.key"))
                assert not probe(port, "PROBE")
        finally:
            server.terminate()
            server.wait(timeout=10)
    assert not probe(_port(), "PROBE")
