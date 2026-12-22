"""Start an isolated loopback-only Signal Desk fixture without changing Docker contexts."""

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from local_env import ADDABLE_KEYS, LOCAL_KEYS, create

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = Path.home() / ".local/state/buddy-child-ai/signal-desk"
WEB = ROOT / "apps/web-console"


@dataclass(frozen=True, slots=True)
class Desk:
    project: str
    api_port: int
    web_port: int

    @property
    def api(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def web(self) -> str:
        return f"http://127.0.0.1:{self.web_port}"

    def validate(self) -> None:
        if not re.fullmatch(r"buddy-signal-desk-[0-9a-f]{10}", self.project) or (
            type(self.api_port) is not int
            or type(self.web_port) is not int
            or not 1024 <= self.api_port <= 65535
            or not 1024 <= self.web_port <= 65535
            or self.api_port == self.web_port
        ):
            raise ValueError("invalid disposable Signal Desk project or ports")


def state(directory: Path, *, start: bool, api_port: int, web_port: int) -> Desk:
    if directory.is_symlink() or directory.resolve().is_relative_to(ROOT):
        raise ValueError(
            "fixture credentials must stay in a private directory outside the checkout"
        )
    if start:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory_stat = directory.stat()
    if (
        not stat.S_ISDIR(directory_stat.st_mode)
        or directory_stat.st_uid != os.getuid()
        or directory_stat.st_mode & 0o077
    ):
        raise PermissionError("fixture state directory must be owner-only")
    path = directory / "state.json"
    if start and not path.exists():
        desk = Desk(f"buddy-signal-desk-{uuid4().hex[:10]}", api_port, web_port)
        desk.validate()
        # Exclusive, private creation; a simultaneous launcher cannot silently
        # swap a previously named Compose project.
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(json.dumps(asdict(desk)))
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as handle:
        metadata = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
            or metadata.st_size > 400
        ):
            raise PermissionError("invalid private fixture state")
        values = json.load(handle)
    if type(values) is not dict or set(values) != {"project", "api_port", "web_port"}:
        raise ValueError("invalid fixture state")
    desk = Desk(values["project"], values["api_port"], values["web_port"])
    desk.validate()
    return desk


def credentials_path(directory: Path) -> Path:
    """Keep existing credentials for already initialized Compose volumes."""
    current, legacy = directory / ".env", directory / "local.env"
    if current.is_symlink() or legacy.is_symlink():
        raise ValueError("fixture credential files must not be symbolic links")
    if current.exists() and legacy.exists():
        raise ValueError("both .env and local.env exist; keep only the original credential file")
    selected = legacy if legacy.exists() else current
    if selected.exists():
        info = selected.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("fixture credential file must be an owner-only regular file")
    return selected


def missing_credentials(path: Path) -> set[str]:
    """Accept only the generator's canonical format for the managed keys."""
    if not path.exists():
        return set(LOCAL_KEYS)
    try:
        contents = path.read_text(encoding="utf-8")
    except UnicodeError:
        raise ValueError("invalid fixture credential file; restore the original file") from None
    seen: set[str] = set()
    for line in contents.splitlines():
        setting = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)(?=\s|[=:]|$)", line)
        if setting is None or (key := setting.group(1)) not in LOCAL_KEYS:
            continue
        if key in seen or not re.fullmatch(key + "=[0-9a-f]{64}", line):
            raise ValueError("invalid fixture credential file; restore the original file")
        seen.add(key)
    return set(LOCAL_KEYS) - seen


def complete_credentials(path: Path) -> bool:
    return not missing_credentials(path)


def prepare_credentials(path: Path, desk: Desk, env: dict[str, str]) -> None:
    """Never mint replacement secrets for a fixture that still owns Docker volumes."""
    missing = missing_credentials(path)
    if missing and missing <= ADDABLE_KEYS:
        # An upgrade of an otherwise intact installation. Existing lines are not changed.
        create(path)
    elif missing:
        try:
            owned = subprocess.check_output(
                [
                    "docker",
                    "volume",
                    "ls",
                    "--quiet",
                    "--filter",
                    f"label=com.docker.compose.project={desk.project}",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError(
                "cannot check fixture volumes; no credentials were generated"
            ) from None
        if owned.strip():
            raise ValueError("fixture volumes exist; restore the original credential file")
        create(path)
    if missing and not complete_credentials(path):
        raise ValueError("incomplete fixture credential file; restore the original file")


def clean_env(desk: Desk) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("BUDDY_", "CHILD_", "COMPOSE_"))
    }
    env.update(
        BUDDY_API_PORT=str(desk.api_port),
        BUDDY_CONSOLE_ORIGIN=desk.web,
        BUDDY_WEB_API_ORIGIN=desk.api,
        BUDDY_DEV_FIXTURES="true",
        BUDDY_P05_FIXTURES="true",
        BUDDY_WORKFLOW_FAKE_PUBLISH="true",
        BUDDY_WORKFLOW_ASK_OWNER="true",
        BUDDY_SHADOW_OBSERVER="true",
    )
    endpoint = env.get("DOCKER_HOST")
    if endpoint:
        if not endpoint.startswith("unix:///"):
            raise ValueError("only a local Docker socket may be used")
        # Docker context takes precedence: never let an ambient context route a
        # fixture command away from the explicitly supplied local socket.
        env.pop("DOCKER_CONTEXT", None)
    return env


# These are dependency healthchecks, not proof that a goal or learner transaction finished.
_CAPABILITIES = {
    "edge_liveness": ("edge",),
    "gateway_db_readiness": ("api", "db"),
    "goal_orchestration": ("api", "db", "temporal", "relay", "worker"),
    "fake_execution": ("api", "db", "temporal", "relay", "worker", "executor"),
    "fake_notifications": ("db", "notifier"),
    "learning_pull": ("db", "learning-feed", "child-db", "child-pull"),
    "shadow_observation": ("db", "child-db", "child-advice", "shadow-observer"),
}
_PS_FIELDS = "{{.Project}}|{{.Service}}|{{.State}}|{{.Health}}"
_STATES = {"created", "running", "restarting", "removing", "paused", "exited", "dead"}


class ReadinessSnapshot(TypedDict):
    inventory: str
    services: dict[str, dict[str, str]]
    capability_checks: dict[str, str]
    end_to_end: str


def capability_snapshot(desk: Desk, output: str | None) -> ReadinessSnapshot:
    expected = {service for services in _CAPABILITIES.values() for service in services}
    rows: dict[str, list[tuple[str, str]]] = {}
    if output is not None:
        for line in output.splitlines():
            fields = line.split("|")
            if len(fields) != 4 or fields[0] != desk.project:
                # Fail closed on unsupported formats or inconsistent project identity.
                output = None
                break
            _, service, process, health = fields
            if service in expected:
                rows.setdefault(service, []).append((process, health))

    processes: dict[str, dict[str, str]] = {}
    for service in sorted(expected):
        matches = rows.get(service, [])
        if output is None or len(matches) > 1:
            process, health = "unknown", "unknown"
        elif not matches:
            process, health = "absent", "unknown"
        else:
            process, health = matches[0]
            process = process if process in _STATES else "unknown"
            health = health if health in {"starting", "healthy", "unhealthy"} else "unchecked"
        processes[service] = {"process": process, "healthcheck": health}

    def summarize(services: tuple[str, ...]) -> str:
        dependencies = [processes[service] for service in services]
        if any(
            item["process"] not in {"running", "unknown"} or item["healthcheck"] == "unhealthy"
            for item in dependencies
        ):
            return "degraded"
        if all(item == {"process": "running", "healthcheck": "healthy"} for item in dependencies):
            return "checks_passed"
        return "unchecked"

    return {
        "inventory": "unavailable" if output is None else "observed",
        "services": processes,
        "capability_checks": {name: summarize(deps) for name, deps in _CAPABILITIES.items()},
        "end_to_end": "not_run",
    }


def report_readiness(
    desk: Desk, compose: list[str], env: dict[str, str], *, required: list[str]
) -> None:
    try:
        # Only allowlisted columns; never include commands, labels, ports or environment values.
        output = subprocess.check_output(
            [*compose, "ps", "--all", "--format", _PS_FIELDS],
            cwd=ROOT,
            env=env,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        output = None
    report = capability_snapshot(desk, output)
    print(json.dumps(report, sort_keys=True))
    if report["inventory"] == "unavailable":
        raise SystemExit(2)
    if any(report["capability_checks"][name] != "checks_passed" for name in required):
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("up", "preview", "token", "status", "readiness", "stop")
    )
    parser.add_argument("--state-dir", type=Path, default=DEFAULT)
    parser.add_argument("--api-port", type=int, default=8021)
    parser.add_argument("--web-port", type=int, default=4173)
    parser.add_argument(
        "--require-capability",
        action="append",
        choices=sorted(_CAPABILITIES),
        default=[],
        help="readiness only; exit 1 unless the named dependency checks passed (repeatable)",
    )
    args = parser.parse_args()
    if args.require_capability and args.command != "readiness":
        parser.error("--require-capability is only available with readiness")
    directory = args.state_dir.expanduser().absolute()
    desk = state(
        directory, start=args.command == "up", api_port=args.api_port, web_port=args.web_port
    )
    env = clean_env(desk)
    if args.command == "preview":
        if not (WEB / "dist/index.html").is_file():
            raise ValueError("Build apps/web-console with npm ci and npm run build first.")
        subprocess.run(
            ["npm", "run", "preview", "--", "--port", str(desk.web_port), "--strictPort"],
            cwd=WEB,
            env=env,
            check=True,
        )
        return
    if not env.get("DOCKER_HOST"):
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'],
            cwd=ROOT,
            env=env,
            text=True,
            timeout=10,
        ).strip()
        if not endpoint.startswith("unix:///"):
            raise ValueError("select a local Docker socket before running the fixture")
    compose = (
        ["docker-compose"] if shutil.which("docker-compose") is not None else ["docker", "compose"]
    )
    credentials = credentials_path(directory)
    if args.command != "up" and not credentials.is_file():
        raise ValueError("fixture credential file is missing; restore it before using this stack")
    compose += [
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(credentials),
        "-p",
        desk.project,
        "--profile",
        "workflow",
        "--profile",
        "fake-executor",
        "--profile",
        "notifications",
        "--profile",
        "learning",
        "--profile",
        "shadow",
    ]
    if args.command == "readiness":
        report_readiness(desk, compose, env, required=args.require_capability)
        return
    if args.command == "up":
        prepare_credentials(credentials, desk, env)
        cmd = ["up", "--build", "--wait", "--wait-timeout", "120"]
    elif args.command == "token":
        cmd = ["exec", "-T", "api", "python", "-m", "buddy.dev_fixture", "token", "owner-a"]
    elif args.command == "status":
        cmd = ["ps", "--all"]
    else:
        # Preserve the fixture database, history and receipts. No volume deletions.
        cmd = ["stop"]
    subprocess.run([*compose, *cmd], cwd=ROOT, env=env, check=True)
    if args.command == "up":
        print(f"Local fixture API ready at {desk.api}; console preview uses {desk.web}.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, subprocess.CalledProcessError) as error:
        if isinstance(error, (OSError, subprocess.CalledProcessError)):
            raise SystemExit(
                "Local Signal Desk command failed; check the local setup and retry."
            ) from None
        raise SystemExit(str(error)) from None
