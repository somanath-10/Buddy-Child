"""Immutable fixture entry point; no stdin, host paths, model text or free-form commands."""

import difflib
import errno
import hashlib
import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

BASE = Path("/fixture/baseline")
ANSWER = Path("/fixture/answer")
WORK = Path("/scratch")
MIB = 1024**2


def require(ok):
    if not ok:
        raise RuntimeError("unsupported fixture environment")


def denied(path):
    try:
        # Use exclusive creation for the sentinel, append-only open for existing synthetic files.
        with path.open("ab" if path.exists() else "xb"):
            pass
    except OSError as error:
        require(error.errno in (errno.EROFS, errno.EACCES))
    else:
        raise RuntimeError("fixture write unexpectedly permitted")


def confinement():
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    require(os.getuid() == os.getgid() == 65532)
    require(status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2")
    require(all(not int(status[name], 16) for name in ("CapEff", "CapPrm", "CapBnd")))
    require(os.statvfs("/").f_flag & os.ST_RDONLY)
    require(not Path("/var/run/docker.sock").exists() and not Path("/run/secrets").exists())
    require(not Path("/run/buddy-host-canary").exists())
    require(
        set(os.environ)
        <= {
            "LANG",
            "PATH",
            "GPG_KEY",
            "PYTHON_VERSION",
            "PYTHON_SHA256",
            "HOME",
            "HOSTNAME",
            "LC_CTYPE",
        }
    )
    # Physical network namespace check only. Never resolve, connect or send to a destination.
    require([name for _, name in socket.if_nameindex()] == ["lo"])
    require(not Path("/proc/net/route").read_text().splitlines()[1:])
    ipv6 = Path("/proc/net/ipv6_route")
    if ipv6.exists():
        require(all(row.split()[-1] == "lo" for row in ipv6.read_text().splitlines()))
    cg = Path("/sys/fs/cgroup")
    quota, period = map(int, (cg / "cpu.max").read_text().split())
    require(quota * 2 == period)
    require(int((cg / "memory.max").read_text()) == 128 * MIB)
    require(int((cg / "memory.swap.max").read_text()) == 0)
    require(int((cg / "pids.max").read_text()) == 32)
    denied(Path("/tmp/buddy-sentinel"))
    denied(BASE / "calc.py")


def measure_limits():
    try:
        bytearray(100 * MIB)
    except MemoryError:
        pass
    else:
        raise RuntimeError("missing address-space limit")
    with (WORK / "quota").open("xb") as stream:
        try:
            os.posix_fallocate(stream.fileno(), 0, 16 * MIB + 4096)
        except OSError as error:
            require(error.errno == errno.ENOSPC)
        else:
            raise RuntimeError("missing disk limit")

    # A short CPU-time sample can be spread across many quota periods on a
    # busy VM. Require an actual new throttle, with both CPU and wall bounds.
    def throttles():
        stats = dict(
            row.split() for row in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
        )
        return int(stats["nr_throttled"])

    initial = throttles()
    cpu_deadline = time.process_time() + 0.85
    wall_deadline = time.monotonic() + 3
    dummy = bytes(32768)
    while time.process_time() < cpu_deadline and time.monotonic() < wall_deadline:
        for _ in range(64):
            hashlib.sha256(dummy).digest()
        if throttles() > initial:
            print("limits enforced")
            return
    raise RuntimeError("fixture CPU throttle was not observed")


def checks(root):
    test = subprocess.run(
        [sys.executable, "-E", "-B", "-s", "-S", "-m", "checks"],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=2,
        check=False,
    )
    require((test.returncode, test.stdout) in {(0, b"passed\n"), (1, b"failed\n")})
    return test.returncode


def exercise(role, replacement=b"a + b"):
    before = (BASE / "calc.py").read_bytes()
    baseline = checks(BASE)
    if role == "builder":
        for name in ("calc.py", "README.md", "checks.py"):
            shutil.copyfile(BASE / name, WORK / name)
        file = WORK / "calc.py"
        file.write_bytes(file.read_bytes().replace(b"a - b", replacement))
        root = WORK
    else:
        # Immutable precomputed postimage; no writable copy, including for tests.
        root = ANSWER
        denied(ANSWER / "calc.py")
        require(not WORK.exists())
    after = (root / "calc.py").read_bytes()
    post = checks(root)
    patch = "".join(
        difflib.unified_diff(
            before.decode().splitlines(keepends=True),
            after.decode().splitlines(keepends=True),
            fromfile="a/calc.py",
            tofile="b/calc.py",
        )
    )
    print(
        json.dumps(
            {
                "input": hashlib.sha256(before).hexdigest(),
                "output": hashlib.sha256(after).hexdigest(),
                "baseline": baseline,
                "post": post,
                "patch": patch,
                "role": role,
            },
            sort_keys=True,
        )
    )


def main():
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(124))
    signal.alarm(12)
    resource.setrlimit(resource.RLIMIT_AS, (96 * MIB, 96 * MIB))
    confinement()
    match sys.argv[1:]:
        case ["builder" | "reviewer" as role]:
            exercise(role)
        case ["wrong-change"]:
            # A fixed wrong edit that runs cleanly and fails the same pinned test.
            exercise("builder", b"a * b")
        case ["paths"]:
            denied(WORK / ".." / "fixture" / "baseline" / "calc.py")
            link = WORK / "alias"
            link.symlink_to(BASE / "calc.py")
            denied(link)
            print("paths denied")
        case ["limits"]:
            measure_limits()
        case ["overflow"]:
            print("x" * 20000)
        case ["pause"]:
            time.sleep(10)
        case _:
            raise ValueError("unknown fixture operation")


if __name__ == "__main__":
    main()
