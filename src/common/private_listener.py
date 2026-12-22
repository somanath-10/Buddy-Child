"""Optional server-side TLS for private listeners, and container health probes.

``serve`` runs an ASGI factory with uvicorn over plain HTTP, or over TLS when
both ``<PREFIX>_TLS_CERT_FILE`` and ``<PREFIX>_TLS_KEY_FILE`` name absolute
files. ``probe`` checks that the local listener answers HTTP, over TLS when
configured, and pins the listener's own certificate instead of trusting any.
``reach`` checks that a worker's dependencies accept connections; it is a
dependency check, not proof that the worker completed any work.
"""

import argparse
import os
import re
import socket
import ssl
from collections.abc import Mapping
from http.client import HTTPConnection, HTTPException, HTTPSConnection

_PREFIX = re.compile(r"[A-Z][A-Z0-9_]{0,40}")
_STATUS_OK = range(100, 600)


def listener_tls_files(
    prefix: str, environ: Mapping[str, str] | None = None
) -> tuple[str, str] | None:
    """Return (certificate, key) when TLS is configured; refuse a half configuration."""
    if not _PREFIX.fullmatch(prefix):
        raise ValueError("invalid TLS environment prefix")
    env = os.environ if environ is None else environ
    cert = env.get(f"{prefix}_TLS_CERT_FILE", "")
    key = env.get(f"{prefix}_TLS_KEY_FILE", "")
    if not cert and not key:
        return None
    if not cert or not key or not os.path.isabs(cert) or not os.path.isabs(key):
        raise ValueError(f"{prefix}_TLS_CERT_FILE and {prefix}_TLS_KEY_FILE must both be absolute")
    return cert, key


def loopback_connection(port: int, tls: tuple[str, str] | None, timeout: float) -> HTTPConnection:
    """Connect to this container's listener; with TLS, accept only its configured certificate."""
    if tls is None:
        connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
        connection.connect()
        return connection
    with open(tls[0], encoding="ascii") as source:
        expected = ssl.PEM_cert_to_DER_cert(source.read())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # The loopback name never matches the service certificate; pin its exact bytes instead.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    secure = HTTPSConnection("127.0.0.1", port, timeout=timeout, context=context)
    secure.connect()
    peer = (
        secure.sock.getpeercert(binary_form=True)
        if isinstance(secure.sock, ssl.SSLSocket)
        else None
    )
    if peer != expected:
        secure.close()
        raise ssl.SSLError("listener presented an unexpected certificate")
    return secure


def probe(port: int, prefix: str, path: str = "/", timeout: float = 2.0) -> bool:
    """True when the local listener completes an HTTP exchange; no credentials are sent."""
    try:
        connection = loopback_connection(port, listener_tls_files(prefix), timeout)
    except (OSError, ValueError):
        return False
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            return response.status in _STATUS_OK
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def reach(targets: list[str], timeout: float = 2.0) -> bool:
    """True when every ``host:port`` accepts a TCP connection; nothing is sent."""
    for target in targets:
        host, _, port = target.rpartition(":")
        if not host or not port.isdigit() or not 0 < int(port) < 65536:
            return False
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                pass
        except OSError:
            return False
    return True


def serve(app: str, port: int, prefix: str) -> None:
    import uvicorn

    tls = listener_tls_files(prefix)
    uvicorn.run(
        app,
        factory=True,
        host="0.0.0.0",
        port=port,
        access_log=False,
        proxy_headers=False,
        ssl_certfile=tls[0] if tls else None,
        ssl_keyfile=tls[1] if tls else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    run = sub.add_parser("serve", help="serve an ASGI factory, with TLS if configured")
    run.add_argument("app")
    check = sub.add_parser("probe", help="exit 0 if the local listener answers HTTP(S)")
    for command in (run, check):
        command.add_argument("--port", type=int, default=8080)
        command.add_argument(
            "--tls-env", required=True, help="environment prefix, e.g. CHILD_ADVICE"
        )
    deps = sub.add_parser("reach", help="exit 0 if every host:port accepts TCP")
    deps.add_argument("targets", nargs="+")
    args = parser.parse_args(argv)
    if args.mode == "reach":
        return 0 if reach(args.targets) else 1
    if args.mode == "probe":
        return 0 if probe(args.port, args.tls_env) else 1
    serve(args.app, args.port, args.tls_env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
