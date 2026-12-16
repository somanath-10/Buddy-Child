import socket

import pytest

from local_coder.core import approvals, workspace


@pytest.fixture
def shell(tmp_path):
    run = tmp_path / "run"
    (run / "workspace").mkdir(parents=True)
    token = approvals.GATE.set(lambda action, details: None)
    try:
        yield workspace.Workspace(run, allow_network=True)
    finally:
        approvals.GATE.reset(token)


def test_control_api_is_unreachable_even_when_network_enabled(shell):
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        try:
            listener.bind(("127.0.0.1", 8787))
            listener.listen()
        except OSError as exc:
            import errno

            if exc.errno != errno.EADDRINUSE:
                raise
        with socket.create_connection(("127.0.0.1", 8787), timeout=1):
            pass
        result = shell.command(
            "python3 -c \"import socket; socket.create_connection(('127.0.0.1',8787),timeout=1)\""
        )
        assert result["exit_code"] != 0
        assert "Operation not permitted" in result["output"], result
    finally:
        listener.close()


def test_control_credentials_are_not_readable(shell, tmp_path, monkeypatch):
    root = tmp_path / "application"
    control = root / ".runtime/control"
    control.mkdir(parents=True)
    secret = control / "session.token"
    secret.write_text("do-not-expose-this")
    monkeypatch.setattr(workspace, "ROOT", root)
    result = shell.command(f"cat '{secret}'")
    assert result["exit_code"] != 0
    assert "do-not-expose-this" not in result["output"]
