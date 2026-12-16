import argparse
import sys
import tempfile
from pathlib import Path

from .core.approvals import approve, terminal_text
from .core.constants import ENDPOINT, MODEL
from .core.engine import apply_run, run_agent
from .core.ollama import api
from .core.workspace import Workspace


def doctor(args):
    approve(
        "Inspect the local Ollama runtime",
        {"endpoint": ENDPOINT, "requests": ["version", "installed models"]},
    )
    print("Ollama:", api("/api/version")["version"])
    models = [m["name"] for m in api("/api/tags")["models"]]
    print("Installed models:", ", ".join(models) or "none")
    if not any(m in {MODEL, MODEL + ":latest"} for m in models):
        raise RuntimeError("The local-coder model alias is missing.")
    with tempfile.TemporaryDirectory(prefix="local-coder-doctor-") as name:
        run = Path(name).resolve()
        (run / "workspace").mkdir()
        ws = Workspace(run)
        result = ws.command("python3 -c 'print(2+2)'", 20)
        if result["exit_code"] != 0 or "4" not in result["output"]:
            raise RuntimeError("Sandbox command execution failed: " + result["output"])
        print("Sandboxed shell: OK")
    return 0


def ask(args):
    approve(
        "Send a question to the local model",
        {"model": args.model, "endpoint": ENDPOINT, "question": args.question, "tools": "none"},
    )
    response = api(
        "/api/chat",
        {
            "model": args.model,
            "stream": False,
            "think": False,
            "messages": [{"role": "user", "content": args.question}],
            "options": {"num_ctx": 8192, "num_predict": 2048},
        },
    )
    print(terminal_text(response["message"].get("content", "")))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("doctor", help="Check the local runtime and sandbox")
    question = sub.add_parser("ask", help="Ask a coding question, after explicit approval")
    question.add_argument("question")
    question.add_argument("--model", default=MODEL)
    run = sub.add_parser("run", help="Implement a task with approval before every action")
    run.add_argument("--repo", required=True)
    run.add_argument("--task", required=True)
    run.add_argument("--verify", help="Independent test/build command; required for verified status")
    run.add_argument("--model", default=MODEL)
    run.add_argument("--context", type=int, default=16384)
    run.add_argument("--max-steps", type=int, default=80)
    run.add_argument("--max-minutes", type=int, default=60)
    run.add_argument("--repair-rounds", type=int, default=4)
    run.add_argument("--max-copy-mb", type=int, default=512)
    run.add_argument(
        "--allow-network", action="store_true", help="Permit dependency downloads in shell commands"
    )
    apply = sub.add_parser("apply", help="Apply a reviewed run; refuse conflicting original changes")
    apply.add_argument("run")
    apply.add_argument("--allow-unverified", action="store_true")
    args = parser.parse_args()
    try:
        return {"run": run_agent, "apply": apply_run, "doctor": doctor, "ask": ask}[args.action](args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
