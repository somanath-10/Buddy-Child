"""Bounded PostgreSQL/Temporal fixtures: never connect to a non-disposable source."""

import re
import subprocess
import time
from contextlib import contextmanager
from dataclasses import fields
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
from conftest import POSTGRES_IMAGE, ROOT, TEMPORAL_IMAGE, connect
from psycopg import sql

from common.database import DatabaseSettings


def docker(*args, timeout=30, ok=True):
    result = subprocess.run(
        ["docker", *args], capture_output=True, timeout=timeout, text=True, check=False
    )
    if ok and result.returncode:
        raise RuntimeError(f"disposable Docker operation failed: {args[0]}")
    return result.stdout.strip()


def _check_state(name):
    assert re.fullmatch(r"buddy-p13-[a-z]+-[a-f0-9]{12}", name)
    docker("rm", "--force", "--volumes", name, ok=False)


def _source_container(db):
    # The integration fixture's database host/port is the anchor; no arbitrary
    # env target, production connection string or container selection accepted.
    assert db.host == "127.0.0.1" and re.fullmatch(r"buddy_test_[0-9a-f]{12}", db.name)
    candidates = docker(
        "ps", "--filter", "name=buddy-p00-pg-", "--format", "{{.Names}}"
    ).splitlines()
    exact = [
        name
        for name in candidates
        if re.fullmatch(r"buddy-p00-pg-[0-9a-f]{10}", name)
        and docker("port", name, "5432/tcp") == f"127.0.0.1:{db.port}"
    ]
    assert len(exact) == 1, "local backup source not uniquely identified"
    return exact[0]


def _inventory(directory):
    result = []
    total = 0
    for item in sorted(directory.rglob("*")):
        assert not item.is_symlink()
        if item.is_file():
            current = sha256()
            with item.open("rb") as source:
                while block := source.read(512 * 1024):
                    total += len(block)
                    assert total <= 128 * 1024 * 1024, "synthetic backup byte cap"
                    current.update(block)
            result.append((str(item.relative_to(directory)), current.hexdigest()))
    assert result
    return result, total


@contextmanager
def postgres_base(db):
    source = _source_container(db)
    suffix = uuid4().hex[:12]
    remote = "/tmp/buddy-p13-backup-" + suffix
    role = "buddy_p13_backup_" + suffix
    with connect(db) as conn:
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN REPLICATION NOSUPERUSER NOINHERIT NOCREATEROLE NOCREATEDB"
            ).format(sql.Identifier(role))
        )
        assert conn.execute(
            "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication FROM pg_roles WHERE rolname=%s",
            (role,),
        ).fetchone() == (False, False, False, True)
    docker("exec", source, "mkdir", "-m", "700", remote, f"{remote}/base", f"{remote}/wal")
    try:
        # The short-lived replication role logs in only over the disposable
        # server's own Unix socket (no password, no administrator DB access).
        docker(
            "exec",
            source,
            "pg_basebackup",
            "-U",
            role,
            "-Ft",
            "-Xs",
            "-D",
            f"{remote}/base",
            "--checkpoint=fast",
            "--no-password",
            timeout=35,
        )
        docker(
            "exec",
            "-d",
            source,
            "timeout",
            "35",
            "pg_receivewal",
            "-U",
            role,
            "-D",
            f"{remote}/wal",
            "--synchronous",
            "--no-loop",
            "--no-password",
        )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with connect(db) as conn:
                if conn.execute(
                    "SELECT 1 FROM pg_stat_replication WHERE usename=%s", (role,)
                ).fetchone():
                    break
            time.sleep(0.06)
        else:
            raise RuntimeError("local WAL stream did not start")
        yield source, remote, role
    finally:
        # Only the exact role and directory created on this test-owned container.
        docker("exec", source, "rm", "-rf", "--", remote, ok=False)
        with connect(db) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def postgres_checkpoint(db, *, source, remote, output):
    restore_point = "p13_" + uuid4().hex[:16]
    with connect(db, autocommit=True) as conn:
        [segment] = conn.execute(
            "SELECT pg_walfile_name(pg_create_restore_point(%s))", (restore_point,)
        ).fetchone()
        cut = time.monotonic()
        conn.execute("INSERT INTO public.p13_recovery_witness VALUES ('after_point')")
        conn.execute("SELECT pg_switch_wal()")
    assert re.fullmatch(r"[0-9A-F]{24}", segment)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if docker("exec", source, "ls", f"{remote}/wal/{segment}", ok=False):
            break
        time.sleep(0.08)
    else:
        raise RuntimeError("named restore point WAL did not finish archiving")
    output.parent.mkdir(mode=0o700, exist_ok=True)
    assert int(docker("exec", source, "du", "-sk", remote).split()[0]) <= 128 * 1024
    docker("cp", f"{source}:{remote}", str(output))
    # Open partial WAL files are not valid backup inputs. Keep only the
    # finalized WAL segments pg_receivewal already committed.
    for item in (output / "wal").glob("*.partial"):
        item.unlink()
    inventory, size = _inventory(output)
    assert any(name == f"wal/{segment}" for name, _ in inventory)
    return restore_point, cut, inventory, size


def retarget(db, host, port):
    return type(db)(
        **{
            field.name: (
                current.model_copy(update={"host": host, "port": port})
                if isinstance((current := getattr(db, field.name)), DatabaseSettings)
                else current
            )
            for field in fields(db)
        }
    )


@contextmanager
def restored_postgres(data, package, target, inventory, backup_role):
    assert _inventory(package)[0] == inventory  # fail closed before opening a DB
    name = "buddy-p13-pitr-" + uuid4().hex[:12]
    entry = ROOT / "infrastructure/backup/postgres-pitr-fixture.sh"
    try:
        docker(
            "create",
            "--name",
            name,
            "--publish",
            "127.0.0.1::5432",
            "--pull=never",
            "--env",
            f"P13_RESTORE_POINT={target}",
            POSTGRES_IMAGE,
            "sh",
            "/tmp/p13-pitr.sh",
        )
        docker("cp", str(entry), f"{name}:/tmp/p13-pitr.sh")
        docker("cp", str(package), f"{name}:/tmp/p13-input", timeout=45)
        docker("start", name)
        address = docker("port", name, "5432/tcp")
        host, port = address.rsplit(":", 1)
        assert host == "127.0.0.1"
        restored = retarget(data, host, int(port))
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                with connect(restored.admin) as conn:
                    if conn.execute("SELECT NOT pg_is_in_recovery()").fetchone() == (True,):
                        break
            except psycopg.OperationalError:
                pass
            time.sleep(0.12)
        else:
            raise RuntimeError("fresh PostgreSQL named recovery did not become ready")
        assert re.fullmatch(r"buddy_p13_backup_[0-9a-f]{12}", backup_role)
        with connect(restored.admin) as conn:
            # Physical restore preserves role verifiers; the temporary backup
            # credential must not remain operable on the recovery stack.
            conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(backup_role)))
            assert conn.execute(
                "SELECT rolcanlogin FROM pg_roles WHERE rolname=%s", (backup_role,)
            ).fetchone() == (False,)
        yield restored
    finally:
        _check_state(name)


@contextmanager
def temporal_server(*, backup: Path | None = None):
    name = "buddy-p13-temporal-" + uuid4().hex[:12]
    executable = (
        ("cp /tmp/p13-restore.sqlite /tmp/p13-history.sqlite && " if backup is not None else "")
        + "exec temporal server start-dev --headless --ip 0.0.0.0 --db-filename /tmp/p13-history.sqlite"
    )
    try:
        docker(
            "create",
            "--name",
            name,
            "--publish",
            "127.0.0.1::7233",
            "--pull=never",
            "--entrypoint",
            "sh",
            TEMPORAL_IMAGE,
            "-ec",
            executable,
        )
        if backup is not None:
            docker("cp", str(backup), f"{name}:/tmp/p13-restore.sqlite")
        docker("start", name)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            health = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "temporal",
                    "operator",
                    "cluster",
                    "health",
                    "--address",
                    "127.0.0.1:7233",
                ],
                capture_output=True,
                timeout=3,
                check=False,
            )
            if health.returncode == 0:
                break
            time.sleep(0.14)
        else:
            raise RuntimeError("isolated Temporal fixture failed health check")
        yield name, docker("port", name, "7233/tcp")
    finally:
        _check_state(name)


def stop_and_backup_temporal(name, output):
    assert re.fullmatch(r"buddy-p13-temporal-[a-f0-9]{12}", name)
    docker("stop", "--time", "7", name, timeout=14)
    assert docker("inspect", "--format", "{{.State.ExitCode}}", name) == "0"
    docker("cp", f"{name}:/tmp/p13-history.sqlite", str(output))
    assert output.is_file() and 0 < output.stat().st_size <= 64 * 1024 * 1024
    return sha256(output.read_bytes()).hexdigest()
