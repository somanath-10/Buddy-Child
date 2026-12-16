import argparse
import contextlib
import io
import json
import re
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch

from local_coder.core import approvals, engine, files
from local_coder.core.workspace import Workspace

REAL_APPROVE = approvals.terminal_approve


class HarnessTests(unittest.TestCase):
    def setUp(self):
        token = approvals.GATE.set(lambda action, details: None)
        self.addCleanup(approvals.GATE.reset, token)
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.run = self.base / "run"
        self.run.mkdir()
        (self.run / "workspace").mkdir()
        self.ws = Workspace(self.run)

    def tearDown(self):
        self.temp.cleanup()

    def test_symlinks_and_parent_paths_cannot_escape(self):
        with self.assertRaises(ValueError):
            self.ws.path("../outside.txt")
        (self.ws.root / "link").symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.ws.path("link/outside.txt")

    def test_shell_cannot_modify_other_project(self):
        outside = self.base / "important.txt"
        outside.write_text("preserve")
        result = self.ws.command(f"printf damaged > {outside}")
        self.assertNotEqual(result["exit_code"], 0)
        self.assertEqual(outside.read_text(), "preserve")
        result = self.ws.command("printf okay > inside.txt")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertEqual((self.ws.root / "inside.txt").read_text(), "okay")

    def test_shell_cannot_modify_baseline(self):
        baseline = self.run / "baseline"
        baseline.mkdir()
        original = baseline / "important.txt"
        original.write_text("preserve")
        result = self.ws.command(f"printf damaged > {original}")
        self.assertNotEqual(result["exit_code"], 0)
        self.assertEqual(original.read_text(), "preserve")

    def test_shell_cannot_connect_to_live_services(self):
        result = self.ws.command(
            "python3 -c \"import socket; socket.create_connection(('127.0.0.1',11434),timeout=2)\""
        )
        self.assertNotEqual(result["exit_code"], 0)

    def test_denied_command_is_not_executed(self):
        with patch.object(
            approvals,
            "GATE",
            ContextVar(
                "deny", default=lambda *args: (_ for _ in ()).throw(approvals.PermissionDenied("Denied"))
            ),
        ):
            with self.assertRaises(approvals.PermissionDenied):
                self.ws.command("touch forbidden.txt")
        self.assertFalse((self.ws.root / "forbidden.txt").exists())

    def test_piped_input_cannot_approve_and_shell_cannot_access_tty(self):
        result = self.ws.command("printf 'approve\\n' | python3 -m local_coder.cli ask hello")
        self.assertNotEqual(result["exit_code"], 0)
        self.assertIn("No interactive approval terminal", result["output"])

    def test_fresh_approval_cannot_be_replayed(self):
        tokens = []

        def answer(prompt):
            fresh = re.search(r"'((?:approve )[^']+)'", prompt).group(1)
            tokens.append(fresh)
            return tokens[0]

        with patch.object(approvals, "HERE", self.base), patch.object(approvals, "terminal_answer", answer):
            REAL_APPROVE("First action", {"command": "read one file"})
            with self.assertRaises(approvals.PermissionDenied):
                REAL_APPROVE("Second action", {"command": "edit another file"})
        self.assertNotEqual(tokens[0], tokens[1])
        log = [
            json.loads(line)
            for line in (self.base / ".runtime/control/permissions.jsonl").read_text().splitlines()
        ]
        self.assertEqual([r["decision"] for r in log], ["approved", "denied"])

    def test_approval_fails_closed_without_tty(self):
        with patch.object(approvals, "terminal_answer", side_effect=OSError("No terminal")):
            with self.assertRaises(approvals.PermissionDenied):
                REAL_APPROVE("Action", {})

    def test_command_timeout_terminates_process(self):
        result = self.ws.command("python3 -c 'import time; time.sleep(20)'", timeout=1)
        self.assertTrue(result["timed_out"])
        self.assertLess(result["seconds"], 5)

    def test_edit_requires_unique_old_text(self):
        (self.ws.root / "code.py").write_text("x x")
        with self.assertRaises(ValueError):
            self.ws.tool("edit_file", {"path": "code.py", "old_text": "x", "new_text": "y"})

    def test_snapshot_preserves_dirty_sources_and_omits_secrets(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("print('uncommitted')")
        (source / ".env").write_text("PASSWORD=secret")
        (source / "node_modules").mkdir()
        (source / "node_modules" / "dep.js").write_text("module.exports=1")
        target = self.base / "snapshot"
        files.snapshot(source, target, 10)
        self.assertEqual((target / "code.py").read_text(), (source / "code.py").read_text())
        self.assertFalse((target / ".env").exists())
        self.assertTrue((target / "node_modules").is_symlink())

    def test_apply_refuses_concurrent_original_changes(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("before")
        baseline = self.run / "baseline"
        baseline.mkdir()
        (baseline / "code.py").write_text("before")
        (self.ws.root / "code.py").write_text("after")
        files.dump(self.run / "run.json", {"source": str(source), "status": "verified"})
        (source / "code.py").write_text("user edit")
        with self.assertRaises(ValueError):
            engine.apply_run(argparse.Namespace(run=str(self.run), allow_unverified=False))
        self.assertEqual((source / "code.py").read_text(), "user edit")

    def test_apply_backs_up_original(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("before")
        (self.run / "baseline").mkdir()
        (self.run / "baseline" / "code.py").write_text("before")
        (self.ws.root / "code.py").write_text("after")
        files.dump(self.run / "run.json", {"source": str(source), "status": "verified"})
        engine.apply_run(argparse.Namespace(run=str(self.run), allow_unverified=False))
        self.assertEqual((source / "code.py").read_text(), "after")
        self.assertEqual((self.run / "apply-backup" / "code.py").read_text(), "before")

    def test_apply_rechecks_original_after_waiting_for_approval(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("before")
        (self.run / "baseline").mkdir()
        (self.run / "baseline" / "code.py").write_text("before")
        (self.ws.root / "code.py").write_text("after")
        files.dump(self.run / "run.json", {"source": str(source), "status": "verified"})

        def user_reviews(action, details):
            (source / "code.py").write_text("concurrent user edit")

        token = approvals.GATE.set(user_reviews)
        try:
            with self.assertRaisesRegex(ValueError, "changed during approval"):
                engine.apply_run(argparse.Namespace(run=str(self.run), allow_unverified=False))
        finally:
            approvals.GATE.reset(token)
        self.assertEqual((source / "code.py").read_text(), "concurrent user edit")

    def test_apply_rejects_patch_changed_during_approval(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("before")
        (self.run / "baseline").mkdir()
        (self.run / "baseline" / "code.py").write_text("before")
        (self.ws.root / "code.py").write_text("after")
        files.dump(self.run / "run.json", {"source": str(source), "status": "verified"})
        token = approvals.GATE.set(lambda action, details: (self.ws.root / "code.py").write_text("different"))
        try:
            with self.assertRaisesRegex(ValueError, "Patch changed during approval"):
                engine.apply_run(argparse.Namespace(run=str(self.run), allow_unverified=False))
        finally:
            approvals.GATE.reset(token)
        self.assertEqual((source / "code.py").read_text(), "before")

    def test_failed_verification_returns_to_agent_for_repair(self):
        source = self.base / "source"
        source.mkdir()
        (source / "fix.py").write_text("result = 1\n")
        replies = []
        for name, params in [
            ("finish", {"status": "done", "summary": "Premature finish"}),
            ("edit_file", {"path": "fix.py", "old_text": "result = 1", "new_text": "result = 2"}),
            ("finish", {"status": "done", "summary": "Repaired"}),
        ]:
            replies.append(
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"function": {"name": name, "arguments": params}}],
                    }
                }
            )
        seen = []

        def fake_api(route, data):
            seen.append(json.loads(json.dumps(data)))
            return replies.pop(0)

        args = argparse.Namespace(
            repo=str(source),
            model="test",
            task="Fix result",
            verify="python3 -c 'import fix; assert fix.result == 2'",
            allow_network=False,
            max_copy_mb=10,
            max_steps=5,
            max_minutes=1,
            context=8192,
            repair_rounds=2,
        )
        with (
            patch.object(engine, "STATE", self.base / "runs"),
            patch.object(engine, "api", fake_api),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = engine.run_agent(args)
        report = json.loads(next((self.base / "runs").glob("*/run.json")).read_text())
        self.assertEqual(result, 0, report)
        self.assertTrue(
            any("Independent verification FAILED" in m.get("content", "") for m in seen[1]["messages"])
        )
        self.assertEqual((source / "fix.py").read_text(), "result = 1\n")

    def test_denial_stops_run_without_alternate_tool_or_model_request(self):
        source = self.base / "source"
        source.mkdir()
        (source / "code.py").write_text("preserve")
        response = {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "write_file",
                            "arguments": {"path": "code.py", "content": "changed"},
                        }
                    },
                    {"function": {"name": "run_command", "arguments": {"command": "touch bypass.txt"}}},
                ],
            }
        }
        args = argparse.Namespace(
            repo=str(source),
            model="test",
            task="Task",
            verify=None,
            allow_network=False,
            max_copy_mb=10,
            max_steps=5,
            max_minutes=1,
            context=8192,
            repair_rounds=2,
        )

        def permission(action, details):
            if action == "Execute one model tool action":
                raise approvals.PermissionDenied("Denied by user")

        with (
            patch.object(engine, "STATE", self.base / "runs"),
            patch.object(engine, "api", return_value=response) as model,
            patch.object(approvals, "GATE", ContextVar("permission", default=permission)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = engine.run_agent(args)
        self.assertEqual(result, 2)
        self.assertEqual(model.call_count, 1)
        run = next((self.base / "runs").iterdir())
        self.assertEqual(json.loads((run / "run.json").read_text())["status"], "permission_denied")
        self.assertFalse((run / "workspace/bypass.txt").exists())
        self.assertEqual((run / "workspace/code.py").read_text(), "preserve")

    def test_compaction_keeps_tool_calls_with_their_results(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        for i in range(20):
            messages.extend(
                [
                    {"role": "assistant", "tool_calls": [{"function": {"name": "read_file"}}]},
                    {"role": "tool", "content": str(i) + "x" * 5000},
                ]
            )
        compacted = engine.compact(messages, "Read and fix")
        self.assertLess(len(json.dumps(compacted)), 36000)
        for i, msg in enumerate(compacted):
            if msg["role"] == "tool":
                self.assertEqual(compacted[i - 1]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
