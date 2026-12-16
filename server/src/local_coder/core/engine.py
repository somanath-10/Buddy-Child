import datetime as dt
import json
import shlex
import shutil
import time
import uuid
from pathlib import Path

from .approvals import PermissionDenied, approve, terminal_text
from .constants import ENDPOINT, HERE, STATE, SYSTEM, TOOLS
from .files import changes, digest, dump, snapshot
from .ollama import api
from .workspace import Workspace


def compact(messages, plan):
    """Keep complete assistant/tool groups, preventing orphaned tool responses."""
    if len(json.dumps(messages)) <= 36000:
        return messages
    groups = []
    for msg in messages[2:]:
        if msg["role"] == "tool" and groups:
            groups[-1].append(msg)
        else:
            groups.append([msg])
    kept = []
    used = len(json.dumps(messages[:2]))
    for group in reversed(groups):
        size = len(json.dumps(group))
        if kept and used + size > 26000:
            break
        kept.insert(0, group)
        used += size
    checkpoint = {
        "role": "user",
        "content": "Earlier observations were compacted. Files and logs are retained. "
        "Re-read files as needed. Current recorded plan:\n" + (plan or "No plan recorded."),
    }
    return messages[:2] + [checkpoint] + [m for group in kept for m in group]


def run_agent(args, emit=print, on_created=None):
    source = Path(args.repo).expanduser().resolve()
    if not source.is_dir():
        raise ValueError("--repo must be an existing project directory.")
    if source == Path.home() or source == Path("/") or HERE.is_relative_to(source):
        raise ValueError("Choose a specific project, not HOME, /, or the harness parent.")
    approve(
        "Set up an isolated coding run",
        {
            "source_project": str(source),
            "task": args.task,
            "model": args.model,
            "action": "Read and copy project source; maintain run logs, baselines, and patch reports",
            "original_project_writes": False,
            "network_option": args.allow_network,
        },
    )
    STATE.mkdir(parents=True, exist_ok=True)
    run = STATE / (dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    run.mkdir()
    metadata = {
        "source": str(source),
        "model": args.model,
        "task": args.task,
        "verify": args.verify,
        "allow_network": args.allow_network,
        "created": dt.datetime.now().isoformat(),
        "status": "starting",
    }
    dump(run / "run.json", metadata)
    if on_created:
        on_created(run)
    snapshot(source, run / "workspace", args.max_copy_mb)
    shutil.copytree(
        run / "workspace",
        run / "baseline",
        ignore=lambda current, names: [n for n in names if (Path(current) / n).is_symlink()],
    )
    workspace = Workspace(run, args.allow_network)
    task = (
        args.task
        + "\nIndependent verification command: "
        + (args.verify or "Not supplied; report verification limitations.")
    )
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    status, summary, verification = "incomplete", "Step budget exhausted.", None
    started = time.monotonic()
    emit(
        f"Run: {run}\nModel: {args.model}\nOriginal project is preserved. Working in an isolated copy.",
        flush=True,
    )
    retries = 0
    try:
        for step in range(1, args.max_steps + 1):
            if time.monotonic() - started > args.max_minutes * 60:
                summary = "Time budget exhausted. Partial changes are saved."
                break
            messages = compact(messages, workspace.plan)
            request = {
                "model": args.model,
                "messages": messages,
                "tools": TOOLS,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "options": {"num_ctx": args.context, "num_predict": 4096, "temperature": 0.2},
            }
            preview = run / "pending-model-request.json"
            dump(preview, request)
            approve(
                "Send context to the local model",
                {
                    "model": args.model,
                    "endpoint": ENDPOINT,
                    "step": step,
                    "task": args.task,
                    "messages": len(messages),
                    "full_request_preview": str(preview),
                },
            )
            response = api("/api/chat", request)
            msg = response["message"]
            msg.pop("thinking", None)
            messages.append(msg)
            with (run / "events.jsonl").open("a") as f:
                f.write(
                    json.dumps(
                        {
                            "step": step,
                            "message": msg,
                            "eval_count": response.get("eval_count"),
                            "eval_duration": response.get("eval_duration"),
                        }
                    )
                    + "\n"
                )
            text = msg.get("content", "").strip()
            if text:
                emit(terminal_text(text), flush=True)
            calls = msg.get("tool_calls") or []
            submitted = None
            for call in calls:
                function = call.get("function", {})
                name = function.get("name", "")
                params = function.get("arguments", {})
                if isinstance(params, str):
                    try:
                        params = json.loads(params)
                    except json.JSONDecodeError:
                        params = {}
                emit(
                    terminal_text(
                        f"[{step}/{args.max_steps}] {name}"
                        + (": " + str(params.get("command", params.get("path", "")))[:180])
                    ),
                    flush=True,
                )
                try:
                    result = workspace.tool(name, params)
                    if name == "finish":
                        submitted = params
                except PermissionDenied:
                    raise
                except Exception as exc:
                    result = {"error": str(exc)}
                toolmsg = {"role": "tool", "tool_name": name, "content": json.dumps(result)}
                messages.append(toolmsg)
                with (run / "events.jsonl").open("a") as f:
                    f.write(
                        json.dumps({"step": step, "tool": name, "arguments": params, "result": result}) + "\n"
                    )
            dump(run / "conversation.json", messages)
            if not calls:
                messages.append(
                    {
                        "role": "user",
                        "content": "Continue with tools. When done call finish; "
                        "if you cannot proceed call finish with status=blocked.",
                    }
                )
                continue
            if submitted:
                summary = submitted["summary"]
                if submitted["status"] == "blocked":
                    status = "blocked"
                    break
                if not args.verify:
                    status = "completed_unverified"
                    break
                verification = workspace.command(args.verify, 300)
                dump(run / "verification.json", verification)
                if verification["exit_code"] == 0 and not verification["timed_out"]:
                    status = "verified"
                    break
                retries += 1
                if retries > args.repair_rounds:
                    status = "verification_failed"
                    break
                messages.append(
                    {
                        "role": "user",
                        "content": "Independent verification FAILED. "
                        "Fix the implementation, run the tests, and call finish again.\n"
                        + json.dumps(verification),
                    }
                )
                emit("Independent verification failed; continuing repair loop.", flush=True)
    except PermissionDenied as exc:
        status, summary = "permission_denied", str(exc)
    except KeyboardInterrupt:
        status, summary = "interrupted", "Interrupted; partial changes and logs are saved."
    except Exception as exc:
        status, summary = "error", str(exc)
    rows = changes(run)
    metadata.update(
        {
            "status": status,
            "summary": summary,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "changed_files": len(rows),
            "verification": verification,
        }
    )
    dump(run / "run.json", metadata)
    emit(
        f"\nStatus: {status}\n{terminal_text(summary)}\nChanged files: {len(rows)}\nPatch: {run / 'changes.patch'}\n"
        f"To apply after review:\n  {shlex.quote(str(HERE / 'coder'))} apply {shlex.quote(str(run))}",
        flush=True,
    )
    return 0 if status == "verified" else 2


def apply_run(args):
    run = Path(args.run).expanduser().resolve()
    metadata = json.loads((run / "run.json").read_text())
    if metadata.get("status") != "verified" and not args.allow_unverified:
        raise ValueError("This run is not verified. Inspect it or explicitly use --allow-unverified.")
    source = Path(metadata["source"]).resolve()
    rows = changes(run)
    for row in rows:
        original_path = source / row["path"]
        target = original_path.resolve()
        if not target.is_relative_to(source) or target != original_path:
            raise ValueError("Target escapes the source project.")
        if digest(target) != row["before"]:
            raise ValueError(f"Original changed since snapshot: {row['path']}; refusing to overwrite it.")
    approve(
        "Apply reviewed changes to the original project",
        {
            "source": str(source),
            "files": rows,
            "patch_to_review": str(run / "changes.patch"),
            "backup_directory": str(run / "apply-backup"),
        },
    )
    # Approval may take minutes. Recheck the full batch before the first write.
    for row in rows:
        original_path = source / row["path"]
        target = original_path.resolve()
        if not target.is_relative_to(source) or target != original_path:
            raise ValueError("Target changed to a redirected path during approval.")
        if digest(target) != row["before"]:
            raise ValueError(f"Original changed during approval: {row['path']}; refusing to overwrite it.")
        candidate = run / "workspace" / row["path"]
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(run / "workspace"):
            raise ValueError("Workspace changed to a redirected path during approval.")
        if digest(candidate) != row["after"]:
            raise ValueError(f"Patch changed during approval: {row['path']}; request a new approval.")
    backup = run / "apply-backup"
    backup.mkdir(exist_ok=True)
    for row in rows:
        target = source / row["path"]
        if target.exists():
            saved = backup / row["path"]
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
        if row["after"] is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(run / "workspace" / row["path"], target)
    print(f"Applied {len(rows)} files. Originals backed up under {backup}")
    return 0
