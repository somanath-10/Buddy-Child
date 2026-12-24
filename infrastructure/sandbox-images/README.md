# P06 sealed calculator fixture

This is a development fixture, **not isolation for arbitrary or hostile code**. Use an
owned, disposable Linux Docker engine with cgroup v2, memory/swap/CPU/PID controllers,
the default seccomp profile, and a local Unix socket. Keep the engine, its socket,
credentials and launcher away from model output, generic workers and containers.
The host launcher has engine privileges; it must be run only on a trusted fixture host.

In a checkout with the approved base image already present locally, run:

```sh
.venv/bin/python -m pytest --require-no-skips -q tests/security/test_sandbox.py
```

Use the exact Python base digest in the Dockerfile. A missing base is a preparation
failure, not permission to substitute another image. The build is offline and removes the
shell, package manager and every library that the fixture does not use. The launcher verifies a manifest
of six explicit build inputs before tarring only those bytes. The digest covers each
filename followed by its raw SHA-256 digest, in the order in
`src/fixture_launcher/docker.py`. Only reviewed source changes should update that pin.
Build and admit the actual local image ID before dispatch. No model supplies paths,
commands, environment, build arguments, test input, or arbitrary patch bytes.

Builder modifies only the fixed calculator on a fresh, capped memory filesystem.
A host-only `wrong-change` operation makes one fixed wrong edit to test the failure path.
Reviewer has no writable workspace and independently runs baseline and post tests
using the bundled pair of immutable files. Its reviewed patch must match exactly.
`fixture-readme.txt` becomes the synthetic repository's README. It is inert, untrusted
data and contains no executable commands. The process does not use it as instructions.

Each role checks its effective UID/GID, seccomp mode, dropped capabilities, read-only
filesystem, missing engine socket, environment allowlist, cgroup limits, loopback-only
interface list and kernel route tables. Host tests also inspect Docker network mode
`none`, absent port bindings, private PID namespace and absence of host mounts. These
are **physical configuration and kernel checks**: no DNS queries, connection attempts,
packet probes or external hosts are used. Separate broker tests check typed denials.

Limits: 0.5 CPU, 128 MiB memory with no extra swap, 96 MiB process address space, 32
PIDs, 16 MiB / 128 inodes of Builder scratch space, 16 KiB combined output and at most
12 seconds. Docker logging is off. The host removes by immutable container ID, including
on cancellation. After a crash, reap expired containers on the same pinned image before
resuming; a newer admitted fence also reaps an older attempt of the same logical work.
If the engine is unavailable, restore that local engine and verify cleanup before retry.
No deployment or networked integration is enabled by the tests.
