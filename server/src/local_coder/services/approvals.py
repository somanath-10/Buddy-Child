"""The human approval control plane. Model content never supplies a decision."""

import secrets
import threading
import time
import uuid

from local_coder.core.approvals import PermissionDenied
from local_coder.repositories.store import Store


class BrowserGate:
    def __init__(self, store: Store, run_id: str, cancelled: threading.Event, timeout: int = 900):
        self.store, self.run_id, self.cancelled, self.timeout = store, run_id, cancelled, timeout

    def __call__(self, action: str, details: dict):
        if self.cancelled.is_set():
            raise PermissionDenied("Run cancelled; no further action is permitted.")
        item = {
            "id": uuid.uuid4().hex,
            "run_id": self.run_id,
            "action": action,
            "details": details,
            "challenge": secrets.token_urlsafe(24),
        }
        self.store.add_approval(item)
        self.store.update(self.run_id, status="waiting_approval")
        self.store.event(self.run_id, "approval_requested", {"id": item["id"], "action": action})
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline and not self.cancelled.is_set():
            saved = self.store.approval(item["id"])
            if saved["status"] == "approved":
                self.store.update(self.run_id, status="running")
                self.store.event(self.run_id, "approved", {"id": item["id"], "action": action})
                return
            if saved["status"] == "denied":
                self.cancelled.set()
                self.store.event(self.run_id, "denied", {"id": item["id"], "action": action})
                raise PermissionDenied("Action denied by you. The run has stopped without an alternate tool.")
            self.cancelled.wait(0.2)
        self.store.deny_pending(self.run_id)
        self.cancelled.set()
        raise PermissionDenied("Approval expired or run cancelled. No action was executed.")
