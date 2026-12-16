import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from .approvals import approve
from .constants import ROOT, TOOLS
from .files import walk_files


class Workspace:
    def __init__(self, run, allow_network=False):
        self.run = run.resolve()
        self.root = (run / "workspace").resolve()
        self.allow_network = allow_network
        self.plan = ""
        self.shell_count = 0
        for name in ["tmp", "home", "command-logs"]:
            (self.run / name).mkdir(exist_ok=True)

    def path(self, name):
        p = (self.root / name).resolve()
        if not p.is_relative_to(self.root):
            raise ValueError("Path escapes the isolated workspace (dependency symlinks are read-only).")
        relative = p.relative_to(self.root)
        if any(
            part == ".git" or (part.startswith(".env") and part not in {".env.example", ".env.sample"})
            for part in relative.parts
        ):
            raise ValueError("Git internals and secret environment files are not tool-editable.")
        return p

    def command(self, command, timeout=120):
        approve(
            "Execute one shell command",
            {
                "command": command,
                "directory": str(self.root),
                "timeout_seconds": max(1, min(int(timeout), 600)),
                "network_enabled": self.allow_network,
            },
        )
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists():
            raise RuntimeError("This build requires macOS sandbox-exec; refusing unsandboxed execution.")
        # Shell writes are restricted to the copied project and per-run scratch directory.
        # Model downloads, original repositories, Docker volumes, and the host HOME are outside it.
        profile = [
            "(version 1)",
            "(allow default)",
            "(deny file-write*)",
            "(deny network*)",
            '(deny file-read* (literal "/dev/tty") (regex #"^/dev/ttys"))',
            "(deny appleevent-send)",
            '(allow file-write* (literal "/dev/null"))',
        ]
        for writable in [self.root, self.run / "home", self.run / "tmp"]:
            profile.append(f"(allow file-write* (subpath {json.dumps(str(writable))}))")
        if self.allow_network:
            profile.append("(allow network-outbound)")
        profile.append(f"(deny file-read* (subpath {json.dumps(str(ROOT / '.runtime' / 'control'))}))")
        profile.append('(deny network-outbound (remote ip "localhost:8787"))')
        for name in [".ssh", ".aws", ".ollama", ".docker", ".config/gcloud"]:
            profile.append(f"(deny file-read* (subpath {json.dumps(str(Path.home() / name))}))")
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "TERM"}
        }
        env.update(
            {
                "HOME": str(self.run / "home"),
                "TMPDIR": str(self.run / "tmp") + "/",
                "TMP": str(self.run / "tmp"),
                "TEMP": str(self.run / "tmp"),
                "XDG_CACHE_HOME": str(self.run / "home" / ".cache"),
                "PYTHONPYCACHEPREFIX": str(self.run / "tmp" / "pycache"),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                "CI": "1",
                "NO_COLOR": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_GLOBAL": "/dev/null",
            }
        )
        self.shell_count += 1
        logfile = self.run / "command-logs" / f"{self.shell_count:04d}.txt"
        started = time.monotonic()
        timed_out = False
        with logfile.open("w+b") as output:
            process = subprocess.Popen(
                ["/usr/bin/sandbox-exec", "-p", "\n".join(profile), "/bin/zsh", "-c", command],
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                process.wait(timeout=max(1, min(int(timeout), 600)))
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            finally:
                # Do not leave spawned test servers or background jobs behind.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            output.seek(0, 2)
            size = output.tell()
            output.seek(0)
            if size > 14000:
                first = output.read(3000)
                output.seek(-10000, 2)
                body = first + b"\n... output truncated; full log saved ...\n" + output.read()
            else:
                body = output.read()
        return {
            "exit_code": process.returncode,
            "timed_out": timed_out,
            "seconds": round(time.monotonic() - started, 2),
            "output": body.decode(errors="replace"),
            "full_log": str(logfile),
        }

    def tool(self, name, args):
        if name not in {t["function"]["name"] for t in TOOLS}:
            raise ValueError(f"Unknown tool: {name}")
        if name != "run_command":
            approve(
                "Execute one model tool action",
                {"tool": name, "arguments": args, "workspace": str(self.root)},
            )
        if name == "list_files":
            root = self.path(args.get("path", "."))
            depth = max(1, min(args.get("depth", 3), 8))
            return {
                "files": [
                    str(p.relative_to(self.root))
                    for p in walk_files(root)
                    if len(p.relative_to(root).parts) <= depth
                ][:350]
            }
        if name == "read_file":
            p = self.path(args["path"])
            if p.stat().st_size > 2_000_000:
                raise ValueError("File exceeds 2 MB; use a targeted shell command instead.")
            lines = p.read_text().splitlines()
            start = max(1, args.get("start_line", 1))
            end = min(len(lines), start + 249, args.get("end_line", start + 249))
            return {
                "total_lines": len(lines),
                "content": "\n".join(
                    f"{i + 1}: {line}" for i, line in enumerate(lines[start - 1 : end], start - 1)
                ),
            }
        if name == "search":
            pattern = re.compile(args["pattern"])
            matches = []
            for p in walk_files(self.path(args.get("path", "."))):
                if p.stat().st_size > 500_000:
                    continue
                try:
                    lines = p.read_text().splitlines()
                except (UnicodeError, OSError):
                    continue
                for number, line in enumerate(lines, 1):
                    if pattern.search(line):
                        matches.append(f"{p.relative_to(self.root)}:{number}: {line[:400]}")
                        if len(matches) == 100:
                            return {"matches": matches, "truncated": True}
            return {"matches": matches}
        if name in {"write_file", "edit_file"}:
            p = self.path(args["path"])
            if name == "edit_file":
                content = p.read_text()
                old = args["old_text"]
                if not old or content.count(old) != 1:
                    raise ValueError(
                        "old_text must occur exactly once; read the file and supply a unique match."
                    )
                content = content.replace(old, args["new_text"], 1)
            else:
                content = args["content"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
            return {"written": str(p.relative_to(self.root)), "bytes": len(content.encode())}
        if name == "run_command":
            return self.command(args["command"], args.get("timeout", 120))
        if name == "update_plan":
            self.plan = args["plan"]
            (self.run / "plan.txt").write_text(self.plan)
            return {"saved": True}
        if name == "finish":
            return {"submitted": True}
        raise ValueError(f"Unknown tool: {name}")
