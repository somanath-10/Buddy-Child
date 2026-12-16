"""Single-worker orchestration for a 16 GB machine; storage and model policy stay separate."""

import argparse
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from local_coder.api.schemas import CreateRun
from local_coder.core import engine
from local_coder.core.approvals import GATE, PermissionDenied
from local_coder.core.constants import MODEL, ROOT
from local_coder.repositories.store import Conflict, Store
from local_coder.services.approvals import BrowserGate

ACTIVE = {"queued", "running", "waiting_approval", "cancelling", "applying"}


class RunService:
    def __init__(self, store: Store):
        self.store = store
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coding-run")
        self.cancelled: dict[str, threading.Event] = {}
        self.lock = threading.Lock()

    def create(self, spec: CreateRun):
        source = Path(spec.project_path).expanduser().resolve()
        if not Path(spec.project_path).is_absolute() or not source.is_dir():
            raise ValueError("Project must be an absolute path to an existing directory")
        if (
            source in {Path.home(), Path("/")}
            or ROOT.is_relative_to(source)
            or source.is_relative_to(ROOT / ".runtime" / "control")
        ):
            raise ValueError("Choose one project directory outside the control data")
        with self.lock:
            if any(row["status"] in ACTIVE for row in self.store.list()):
                raise Conflict("One run is already active. Finish or cancel it before starting another.")
            run_id = uuid.uuid4().hex
            self.store.create(run_id, spec.model_dump())
            self.cancelled[run_id] = threading.Event()
            self.executor.submit(self._execute, run_id, spec)
        return self.store.get(run_id)

    def _execute(self, run_id: str, spec: CreateRun):
        gate = BrowserGate(self.store, run_id, self.cancelled[run_id])
        token = GATE.set(gate)
        path = None

        def on_created(value):
            nonlocal path
            path = value
            self.store.update(run_id, artifact_path=str(value))

        def emit(*values, **kwargs):
            self.store.event(run_id, "progress", {"text": " ".join(str(value) for value in values)})

        args = argparse.Namespace(
            repo=spec.project_path,
            task=spec.task,
            verify=spec.verify_command,
            allow_network=spec.allow_network,
            max_steps=spec.max_steps,
            max_minutes=spec.max_minutes,
            model=MODEL,
            context=16384,
            repair_rounds=4,
            max_copy_mb=512,
        )
        try:
            self.store.update(run_id, status="running")
            engine.run_agent(args, emit=emit, on_created=on_created)
            result = json.loads((path / "run.json").read_text()) if path else {"status": "permission_denied"}
            self.store.update(run_id, status=result["status"], result=result)
        except PermissionDenied as exc:
            self.store.update(run_id, status="permission_denied", result={"summary": str(exc)})
        except Exception as exc:
            self.store.update(run_id, status="error", result={"summary": str(exc)})
        finally:
            self.store.deny_pending(run_id)
            GATE.reset(token)

    def cancel(self, run_id: str):
        row = self.store.get(run_id)
        if row["status"] not in ACTIVE:
            raise Conflict("This run is not active")
        self.cancelled[run_id].set()
        self.store.deny_pending(run_id)
        self.store.update(run_id, status="cancelling")
        self.store.event(
            run_id,
            "cancel_requested",
            {"note": "No further actions will start. An approved command may finish or time out."},
        )

    def apply(self, run_id: str):
        with self.lock:
            row = self.store.get(run_id)
            if row["status"] != "verified":
                raise Conflict("Only a verified run can be applied")
            if any(item["status"] in ACTIVE for item in self.store.list()):
                raise Conflict("Another run is active")
            self.cancelled[run_id] = threading.Event()
            self.store.update(run_id, status="applying")
            self.executor.submit(self._apply, run_id, row["artifact_path"])

    def _apply(self, run_id: str, path: str):
        token = GATE.set(BrowserGate(self.store, run_id, self.cancelled[run_id]))
        try:
            engine.apply_run(argparse.Namespace(run=path, allow_unverified=False))
            self.store.update(run_id, status="applied")
            self.store.event(run_id, "applied", {"backup": str(Path(path) / "apply-backup")})
        except PermissionDenied:
            self.store.update(run_id, status="verified")
        except Exception as exc:
            self.store.update(run_id, status="verified")
            self.store.event(run_id, "apply_failed", {"error": str(exc)})
        finally:
            self.store.deny_pending(run_id)
            GATE.reset(token)

    def close(self):
        for event in self.cancelled.values():
            event.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
