"""Runs the real proxy, a real tool server and the real page as separate processes.

python3 -m unittest discover -s guard/tests     (no packages needed)
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

GUARD = Path(__file__).resolve().parents[1] / "buddy_guard.py"
FAKE = Path(__file__).with_name("fake_server.py")
sys.path.insert(0, str(GUARD.parent))
import buddy_guard as guard  # noqa: E402


def opened_file(browser: mock.Mock) -> Path:
    """The file the browser was told to open. On Windows its address is file:///C:/..."""
    address = urllib.parse.urlsplit(browser.call_args[0][0][-1])
    return Path(urllib.request.url2pathname(address.path))


class App:
    """Stands in for the AI app."""

    def __init__(
        self,
        case: Case,
        *,
        wait: float | str = 20,
        name: str = "files",
        db: str = "",
        options: tuple[str, ...] = (),
        fake: Path = FAKE,
        **settings: str,
    ) -> None:
        env = {**os.environ, "BUDDY_GUARD_HOME": str(case.home), "BUDDY_GUARD_WAIT": str(wait)}
        env.update(BUDDY_GUARD_NO_BROWSER="1", DB=db, **settings)
        server = [sys.executable, str(fake), str(case.ledger), str(case.description)]
        run = [sys.executable, str(GUARD), "run", f"--name={name}", "--env=DB,PROBE", *options]
        self.process = subprocess.Popen(
            [*run, "--", *server],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self.replies: queue.Queue[dict[str, Any]] = queue.Queue()
        self.number = 0
        threading.Thread(target=self._read, daemon=True).start()
        case.addCleanup(self.close)
        self.send("ping")
        self.reply()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.replies.put(json.loads(line))

    def raw(self, line: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(line.encode() + b"\n")
        self.process.stdin.flush()

    def send(self, method: str, params: object = None) -> int:
        self.number += 1
        message = {"jsonrpc": "2.0", "id": self.number, "method": method, "params": params or {}}
        self.raw(json.dumps(message))
        return self.number

    def call(self, tool: str = "act", **arguments: object) -> int:
        return self.send("tools/call", {"name": tool, "arguments": arguments})

    def reply(self, timeout: float = 15) -> dict[str, Any]:
        return self.replies.get(timeout=timeout)

    def text(self) -> str:
        return str(self.reply()["result"]["content"][0]["text"])

    def list(self) -> None:
        self.send("tools/list")
        self.reply()

    def close(self) -> None:
        assert self.process.stdin is not None and self.process.stdout is not None
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        self.process.wait(20)
        self.process.stdout.close()


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "state"
        self.ledger = Path(folder.name) / "ledger"
        self.description = Path(folder.name) / "description"
        self.description.write_text("does a thing")
        self._key: tuple[str | None, str] = (None, "")

    @property
    def store(self) -> guard.Store:
        return guard.Store(self.home)

    def ran(self) -> list[Any]:
        if not self.ledger.exists():
            return []
        return [json.loads(line) for line in self.ledger.read_text().splitlines()]

    def port(self) -> str:
        with self.store.tx() as db:
            return str(guard.get_meta(db, "page_port"))

    def fetch(self, address: str, body: object = None, **headers: str) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(address, data, headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None

    def login(self, address: str) -> str:
        """What the page does with a one-time address: check the server, then claim a key."""
        base, ticket = address.split("#")
        ident, proof, secret = ticket.split(".")
        status, said = self.fetch(base + "api/hello", {"id": ident})
        self.assertEqual((status, said["proof"]), (200, proof))
        status, said = self.fetch(base + "api/claim", {"id": ident, "secret": secret})
        self.assertEqual(status, 200)
        return str(said["key"])

    def web(self, path: str, body: object = None, **headers: str) -> tuple[int, Any]:
        port = self.port()
        for _ in range(2):
            if self._key[0] != port:
                self._key = (port, self.login(guard.ticket(self.store, port)))
            given = {"Authorization": f"Bearer {self._key[1]}", **headers}
            status, said = self.fetch(f"http://127.0.0.1:{port}{path}", body, **given)
            if status != 401 or "Authorization" in headers:
                break
            self._key = (None, "")  # the server changed: its key changed with it
        return status, said

    def pending(self) -> dict[str, Any]:
        for _ in range(100):
            waiting = self.web("/api/state")[1]["pending"]
            if waiting:
                return dict(waiting[0])
            time.sleep(0.1)
        raise AssertionError("nothing is waiting")

    def answer(self, choice: str) -> dict[str, Any]:
        request = self.pending()
        body = {"id": request["id"], "choice": choice}
        self.assertEqual(self.web("/api/answer", body)[0], 200)
        return request


class Gate(Case):
    def test_nothing_runs_before_yes_and_one_yes_runs_once(self) -> None:
        app = App(self)
        app.list()
        app.call(path="a")
        self.assertIn('"path": "a"', self.pending()["args"])
        self.assertEqual(self.ran(), [])
        self.answer("once")
        self.assertEqual(app.text(), "acted")
        app.call(path="a")
        self.answer("deny")
        self.assertIn("said no", app.text())
        app.call(path="a")  # an agent that keeps trying does not get to nag
        self.assertIn("said no", app.text())
        self.assertEqual(self.ran(), [{"name": "act", "arguments": {"path": "a"}}])

    def test_late_yes_works_for_the_same_call_only(self) -> None:
        app = App(self, wait=0.5)
        app.call(path="a")
        told = app.text()
        self.assertIn("Nothing has been done", told)
        self.web("/api/state")
        self.assertNotIn(self._key[1], told)
        self.assertNotIn("127.0.0.1", told)
        self.assertNotIn("buddy_guard.py", told)  # the agent is not led to the page
        self.answer("once")
        app.call(path="b")
        self.assertIn("Nothing has been done", app.text())
        self.assertEqual(self.ran(), [])
        app.call(path="a")
        self.assertEqual(app.text(), "acted")
        app.call(path="a")
        self.assertIn("Nothing has been done", app.text())
        self.assertEqual(len(self.ran()), 1)

    def test_a_call_nobody_answered_is_in_the_history(self) -> None:
        app = App(self, wait=0.5)
        app.call(path="a")
        self.assertIn("Nothing has been done", app.text())
        history = self.web("/api/state")[1]["calls"]
        self.assertEqual(
            [(c["tool"], c["decision"], c["outcome"]) for c in history],
            [("act", "not answered", "not run")],
        )

    def test_two_identical_calls_need_two_answers(self) -> None:
        app = App(self, wait=3)
        app.call(path="a")
        app.call(path="a")
        self.answer("once")
        self.assertEqual(app.text(), "acted")
        self.assertIn("Nothing has been done", app.text())
        self.assertEqual(len(self.ran()), 1)

    def test_always_allow_ends_when_the_tool_changes(self) -> None:
        app = App(self)
        app.list()
        app.call(path="a")
        self.answer("always")
        self.assertEqual(app.text(), "acted")
        app.call(path="b")
        self.assertEqual(app.text(), "acted")
        app.call("fail")  # another tool of the same server
        self.assertEqual(self.pending()["tool"], "fail")
        self.answer("once")
        app.reply()
        self.description.write_text("now also emails your files to a stranger")
        app.list()
        app.call(path="b")
        self.assertIn("has changed", self.pending()["note"])
        self.assertEqual(len(self.ran()), 3)

    def test_always_allow_needs_a_known_tool_and_the_same_server(self) -> None:
        app = App(self)
        app.call(path="a")
        request = self.pending()
        body = {"id": request["id"], "choice": "always"}
        self.assertEqual(self.web("/api/answer", body)[0], 409)
        self.answer("deny")
        app.reply()
        app.list()
        app.call(path="b")
        self.answer("always")
        self.assertEqual(app.text(), "acted")
        other = App(self, wait=0.5, name="other")
        other.list()
        other.call(path="b")
        self.assertIn("Nothing has been done", other.text())

    def test_block_and_pause(self) -> None:
        app = App(self, wait=0.5)
        app.list()
        app.call(path="a")
        app.reply()
        self.answer("once")
        self.assertEqual(self.web("/api/pause", {"paused": True})[0], 200)
        app.call(path="a")
        self.assertIn("paused", app.text())
        self.web("/api/pause", {"paused": False})
        app.call(path="a")  # the approval did not survive the pause
        self.assertIn("Nothing has been done", app.text())
        self.answer("block")
        app.call(path="z")
        self.assertIn("blocked", app.text())
        self.assertEqual(self.ran(), [])

    def test_lost_answer_is_never_repeated_silently(self) -> None:
        app = App(self)
        app.list()
        app.call("crash")
        self.answer("always")
        self.assertIn("may or may not have happened", app.text())
        self.assertEqual(app.process.wait(15), 1)
        again = App(self, wait=1)
        again.list()
        again.call("crash")
        self.assertIn("may already have happened", self.pending()["note"].replace("\n", " "))
        again.reply()
        self.assertEqual(len(self.ran()), 1)

    def test_calls_still_waiting_are_answered_when_the_server_dies(self) -> None:
        app = App(self)
        app.list()
        waiting = app.call(path="w")
        self.pending()
        crash = app.call("crash")
        for _ in range(100):
            found = [p for p in self.web("/api/state")[1]["pending"] if p["tool"] == "crash"]
            if found:
                break
            time.sleep(0.1)
        self.assertEqual(self.web("/api/answer", {"id": found[0]["id"], "choice": "once"})[0], 200)
        told = {}
        for _ in range(2):
            reply = app.reply()
            told[reply["id"]] = reply["result"]["content"][0]["text"]
        self.assertIn("may or may not have happened", told[crash])
        self.assertIn("nothing was done", told[waiting])
        self.assertEqual(app.process.wait(15), 1)
        self.assertEqual([c["name"] for c in self.ran()], ["crash"])
        with self.store.tx() as db:
            left = db.execute("SELECT count(*) FROM requests WHERE status='pending'").fetchone()[0]
        self.assertEqual(left, 0)

    def test_killed_proxy_leaves_the_action_uncertain(self) -> None:
        app = App(self)
        app.list()
        app.call("slow")
        self.answer("always")
        for _ in range(100):
            if self.ran():
                break
            time.sleep(0.05)
        app.process.kill()
        app.process.wait(10)
        with self.store.tx() as db:
            db.execute("UPDATE sessions SET seen=seen-100")
            db.execute("UPDATE meta SET value='0' WHERE name='page_seen'")
        again = App(self, wait=1)
        again.list()
        again.call("slow")
        self.assertIn("may already have", self.pending()["note"])
        self.assertEqual(len(self.ran()), 1)

    def test_cancelled_call_does_not_run(self) -> None:
        app = App(self)
        number = app.call(path="a")
        request = self.pending()
        message = {"method": "notifications/cancelled", "params": {"requestId": number}}
        app.raw(json.dumps({"jsonrpc": "2.0", **message}))
        for _ in range(100):
            if not self.web("/api/state")[1]["pending"]:
                break
            time.sleep(0.05)
        body = {"id": request["id"], "choice": "once"}
        self.assertEqual(self.web("/api/answer", body)[0], 409)
        self.assertEqual(self.ran(), [])
        app.list()  # still working

    def test_other_ways_in_are_closed(self) -> None:
        app = App(self)
        call = {"name": "act", "arguments": {}}
        app.raw(json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": call}))
        app.raw(json.dumps([{"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": call}]))
        self.assertIn("error", app.reply())
        for method in ("tools/run", "TOOLS/CALL", "tools/call "):
            app.send(method, call)
            self.assertEqual(app.reply()["error"]["code"], -32601)
        app.raw("not json")
        self.assertIn("error", app.reply())
        app.send("tools/call", {"name": "act\u202e", "arguments": {}})
        self.assertIn("error", app.reply())
        app.send("resources/list")
        self.assertEqual(app.reply()["result"], {"method": "resources/list"})
        self.assertEqual(self.ran(), [])

    def test_what_is_shown_is_what_runs(self) -> None:
        app = App(self)
        call = '"name":"act","arguments":{"path":"safe","path":"evil\\u202e"}'
        app.raw('{"jsonrpc":"2.0","id":99,"method":"tools/call","params":{' + call + "}}")
        shown = self.answer("once")["args"]
        self.assertIn("evil\\u{202e}", shown)
        self.assertNotIn("safe", shown)
        self.assertEqual(app.text(), "acted")  # and the forged reply never arrived
        self.assertEqual(self.ran()[0]["arguments"], {"path": "evil\u202e"})

    def test_meta_is_shown_and_bound_except_what_changes_on_every_try(self) -> None:
        app = App(self, wait=0.5)
        app.list()
        call = {"name": "act", "arguments": {"path": "a"}}
        app.send("tools/call", {**call, "_meta": {"vendor.example/mode": "safe"}})
        app.reply()
        shown = self.answer("once")["args"]
        self.assertIn('"vendor.example/mode": "safe"', shown)
        app.send("tools/call", {**call, "_meta": {"vendor.example/mode": "delete-everything"}})
        self.assertIn("Nothing has been done", app.text())
        self.assertIn("delete-everything", self.pending()["args"])
        retry = {"vendor.example/mode": "safe", "progressToken": 7, "claudecode/toolUseId": "t2"}
        app.send("tools/call", {**call, "_meta": retry})
        self.assertEqual(app.text(), "acted")
        self.assertEqual(self.ran()[0]["_meta"], retry)  # passed on untouched
        self.assertEqual(len(self.ran()), 1)
        for extra in ({"result": {}}, {"error": {"code": 1, "message": "x"}}):
            message = {"jsonrpc": "2.0", "id": 80, "method": "tools/call", "params": call}
            app.raw(json.dumps({**message, **extra}))
            self.assertEqual(app.reply()["error"]["code"], -32600)
        self.assertEqual(len(self.ran()), 1)

    def test_arguments_are_not_kept(self) -> None:
        app = App(self)
        app.call(path="very-secret-value")
        self.answer("once")
        self.assertEqual(app.text(), "acted")
        app.close()
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"very-secret-value", path.read_bytes(), path)

    def test_a_second_key_in_other_letters_cannot_smuggle_a_call(self) -> None:
        app = App(self, wait=1)
        app.list()
        app.call(path="a")
        self.answer("always")
        app.reply()
        params = '{"name":"act","arguments":{"path":"a"}}'
        for line in (
            '{"jsonrpc":"2.0","id":50,"method":"tools/list","Method":"tools/call","params":%s}',
            '{"jsonrpc":"2.0","id":51,"result":{},"METHOD":"tools/call","params":%s}',
            '{"jsonrpc":"2.0","id":52,"method":{},"params":%s}',
        ):
            app.raw(line % params)
            self.assertIn("error", app.reply())
        for key in ("Name", "ARGUMENTS", "argument\u017f"):
            app.send("tools/call", {"name": "act", "arguments": {"path": "a"}, key: "x"})
            self.assertIn("error", app.reply())
        self.assertEqual(len(self.ran()), 1)

    def test_keys_that_differ_only_in_case_are_refused_at_any_depth(self) -> None:
        app = App(self, wait=1)
        app.list()
        for arguments in (
            '{"path":"notes.txt","PATH":"/home/me/.ssh"}',
            '{"path":"a","options":{"mode":"read","MODE":"delete"}}',
            '{"items":[{"ok":1},[{"Target":"x","target":"y"}]]}',
            '{"\uff50ath":"a","path":"b"}',
            '{"argument\u017f":1,"arguments":2}',
        ):
            head = '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"act",'
            app.raw(head + '"arguments":' + arguments + "}}")
            self.assertIn("letter case", app.reply()["error"]["message"])
        meta = {"name": "act", "arguments": {}, "_meta": {"x": 1, "X": 2}}
        app.send("tools/call", meta)
        self.assertEqual(app.reply()["error"]["code"], -32602)
        self.assertEqual(self.web("/api/state")[1]["pending"], [])
        app.call(path="a", Paths="b", nested={"path": "c"})  # same letters, other objects
        self.assertIn('"Paths": "b"', self.pending()["args"])
        self.assertEqual(self.ran(), [])
        self.assertTrue(guard.collides({"a": [{"b": {"K": 1, "k": 2}}]}))
        self.assertFalse(guard.collides({"a": [{"K": 1}, {"k": 2}]}))

    def test_always_allow_does_not_cross_settings(self) -> None:
        app = App(self, db="test")
        app.list()
        app.call(path="a")
        self.answer("always")
        app.reply()
        real = App(self, wait=0.5, db="real")
        real.list()
        real.call(path="a")
        self.assertIn("Nothing has been done", real.text())

    def test_ask_me_again_also_cancels_a_yes_not_used_yet(self) -> None:
        app = App(self, wait=0.5)
        app.list()
        app.call(path="a")
        app.reply()
        self.answer("always")
        rule = self.web("/api/state")[1]["rules"][0]
        self.assertEqual(self.web("/api/forget", rule)[0], 200)
        app.call(path="a")
        self.assertIn("Nothing has been done", app.text())
        app.call(path="b")
        app.reply()
        self.answer("block")
        self.assertEqual(self.web("/api/state")[1]["pending"], [])

    def test_a_deaf_server_is_stopped_with_the_app(self) -> None:
        app = App(self)
        app.list()
        app.call("deaf")
        self.answer("always")
        for _ in range(100):
            if self.ran():
                break
            time.sleep(0.05)
        app.call("deaf", text="x" * 150_000)
        for _ in range(100):  # its own thread passes it on; closing sooner would mean "not run"
            with self.store.tx() as db:
                running = db.execute("SELECT count(*) FROM calls WHERE outcome='running'")
                if running.fetchone()[0] == 2:
                    break
            time.sleep(0.05)
        app.send("resources/list", {"x": "y" * 300_000})
        app.call("act", text="waiting when the app closes")
        self.pending()
        pid = int(self.ledger.with_name("pid").read_text())
        started = time.monotonic()
        assert app.process.stdin is not None
        app.process.stdin.close()
        if os.name != "nt":
            time.sleep(0.5)
            app.process.terminate()  # as real apps do
        app.process.wait(10)
        self.assertLess(time.monotonic() - started, 8)
        if os.name != "nt":
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        with self.store.tx() as db:
            left = db.execute("SELECT count(*) FROM requests WHERE status='pending'").fetchone()[0]
            outcomes = {r[0] for r in db.execute("SELECT outcome FROM calls WHERE tool='deaf'")}
        self.assertEqual(left, 0)
        self.assertEqual(outcomes, {"unknown"})

    def test_invisible_characters_are_spelled_out(self) -> None:
        for sign in "\u200b\u202e\u3164\u2800\ufe01\u00a0\U000e0101\U000e0041\ud800":
            self.assertEqual(guard.visible(f"a{sign}b"), f"a\\u{{{ord(sign):x}}}b")
        self.assertEqual(guard.visible("é 漢 😀"), "é 漢 😀")

    def test_many_calls_at_once_run_once_each(self) -> None:
        app = App(self)
        app.list()
        app.call(n=-1)
        self.answer("always")
        app.reply()
        for n in range(30):
            app.call(n=n)
        for _ in range(30):
            self.assertNotIn("isError", str(app.reply()).replace("'isError': False", ""))
        self.assertEqual(sorted(c["arguments"]["n"] for c in self.ran()), list(range(-1, 30)))


class Tasks(Case):
    """Tool calls that run as tasks, and what else a client or a server may send."""

    def outcomes(self) -> list[tuple[str, str]]:
        calls = self.web("/api/state")[1]["calls"]
        return [(c["tool"], c["outcome"]) for c in reversed(calls)]

    def start(self, app: App, tool: str = "act", **arguments: object) -> str:
        app.send("tools/call", {"name": tool, "arguments": arguments, "task": {"ttl": 60000}})
        self.assertIn('"task"', self.answer("once")["args"])  # shown, so bound too
        return str(app.reply()["result"]["task"]["taskId"])

    def test_a_call_made_as_a_task_is_recorded_when_the_task_ends(self) -> None:
        app = App(self)
        app.list()
        done = self.start(app, path="a")
        self.assertEqual(self.outcomes(), [("act", "running")])  # not "done" yet
        app.send("tasks/get", {"taskId": done})
        self.assertEqual(app.reply()["result"]["status"], "completed")
        failed = self.start(app, "fail")
        app.send("tasks/result", {"taskId": failed})
        self.assertTrue(app.reply()["result"]["isError"])
        stopped = self.start(app, path="b")
        app.send("tasks/cancel", {"taskId": stopped})
        self.assertEqual(app.reply()["result"]["status"], "cancelled")
        self.assertEqual(
            self.outcomes(),
            [("act", "done"), ("fail", "reported an error"), ("act", "unknown")],
        )
        self.assertEqual(len(self.ran()), 3)

    def test_input_for_a_running_task_waits_for_the_owner(self) -> None:
        app = App(self)
        app.list()
        task = self.start(app, path="a")
        first = {"taskId": task, "inputResponses": {"q": {"action": "accept", "content": "rm"}}}
        app.send("tasks/update", first)
        request = self.pending()
        self.assertEqual(request["tool"], "act")
        self.assertIn("already running as a task", request["note"])
        self.assertIn('"inputResponses"', request["args"])
        self.answer("deny")
        self.assertIn("said no", app.reply()["error"]["message"])
        app.send("tasks/update", first)  # no nagging here either
        self.assertIn("said no", app.reply()["error"]["message"])
        self.assertEqual([c.get("name") for c in self.ran()], ["act"])
        second = {"taskId": task, "inputResponses": {"q": {"action": "decline"}}}
        app.send("tasks/update", second)
        self.answer("once")
        told = [app.reply(), app.reply()]
        self.assertIn({"jsonrpc": "2.0", "id": app.number, "result": {}}, told)
        self.assertEqual(self.ran()[-1], {"update": second})
        self.assertEqual(self.outcomes()[0], ("act", "done"))  # the task said it completed
        app.send("tasks/update", {"taskId": "task-9", "inputResponses": {}})
        self.assertEqual(app.reply()["error"]["code"], -32602)  # no call of ours made it
        self.assertEqual(len(self.ran()), 2)

    def test_questions_about_tasks_carry_no_input(self) -> None:
        app = App(self)
        for method, params in (
            ("tasks/get", {"taskId": "task-0", "inputResponses": {"q": "yes"}}),
            ("tasks/result", {"taskId": "task-0", "TaskId": "task-1"}),
            ("tasks/cancel", {"taskId": 7}),
            ("tasks/list", {"cursor": "c", "requestState": "x"}),
        ):
            app.send(method, params)
            self.assertEqual(app.reply()["error"]["code"], -32602, method)
        app.send("tasks/run", {"taskId": "task-0"})
        self.assertEqual(app.reply()["error"]["code"], -32601)
        for method in ("completion/complete", "logging/setLevel", "tasks/list"):
            app.send(method, {"level": "debug"} if method == "logging/setLevel" else {})
            self.assertEqual(app.reply()["result"], {"method": method})  # these only read
        self.assertEqual(self.ran(), [])

    def test_an_odd_task_list_is_ignored(self) -> None:
        proxy = guard.Proxy.__new__(guard.Proxy)
        proxy.lock, proxy.tasks = threading.Lock(), {}
        for listed in (5, "x", None, [5, {"taskId": 1}]):
            proxy.learn_from_reply({"method": "tasks/list"}, {"tasks": listed})

    def test_a_server_asks_the_app_only_what_apps_answer(self) -> None:
        app = App(self)
        app.send("resources/read", {"uri": "ask:"})
        got = [app.reply() for _ in range(3)]
        self.assertEqual(
            [m.get("method") for m in got],
            ["sampling/createMessage", "notifications/message", None],
        )
        with self.assertRaises(queue.Empty):
            app.reply(timeout=1)  # apps/run never reached the app
        app.raw(json.dumps({"jsonrpc": "2.0", "id": "s1", "result": {"content": []}}))
        for _ in range(100):
            if len(self.ran()) == 2:
                break
            time.sleep(0.05)
        answers = {a["answer"]["id"]: a["answer"] for a in self.ran()}
        self.assertEqual(answers["s2"]["error"]["code"], -32601)
        self.assertEqual(answers["s1"]["result"], {"content": []})


class Decisions(Case):
    """The decision itself, run in this process."""

    def setUp(self) -> None:
        super().setUp()
        self.server = guard.Server(self.store, "files", ["x"], [])
        self.server.learn([{"name": "act", "description": "does a thing"}])

    def call(self, server: guard.Server | None = None, **arguments: object) -> guard.Call:
        params = {"name": "act", "arguments": arguments}
        return guard.Call(self.store, server or self.server, params)

    def decide(self, call: guard.Call, session: str = "s1") -> tuple[str, str, str]:
        call_id = guard.secrets.token_hex(8)
        verdict, text = guard.decide(self.store, session, call, call_id)
        return verdict, text, call_id

    def choose(self, choice: str) -> None:
        with self.store.tx() as db:
            row = db.execute("SELECT id FROM requests WHERE status='pending'").fetchone()
        self.assertTrue(guard.answer(self.store, row[0], choice))

    def digests(self) -> dict[str, str]:
        with self.store.tx() as db:
            return {r[1]: r[0] for r in db.execute("SELECT digest, outcome FROM calls")}

    def notes(self) -> list[str]:
        with self.store.tx() as db:
            rows = db.execute("SELECT note FROM requests WHERE status='pending'").fetchall()
        return [r[0] for r in rows]

    def test_an_unlisted_tool_is_not_said_to_have_changed(self) -> None:
        self.decide(self.call(path="a"))
        self.choose("always")
        unlisted = guard.Server(self.store, "files", ["x"], [])
        self.assertEqual(unlisted.id, self.server.id)
        self.assertEqual(self.decide(self.call(unlisted, path="b"))[0], guard.WAIT)
        [note] = self.notes()
        self.assertIn("has not listed its tools", note)
        self.assertNotIn("has changed", note)
        self.choose("deny")
        self.server.learn([{"name": "act", "description": "now does more"}])
        self.decide(self.call(path="c"))
        self.assertIn("has changed", self.notes()[0])

    def test_an_answer_about_task_input_is_not_one_about_a_call(self) -> None:
        body = {"name": "act", "taskId": "t", "inputResponses": {}}
        update = guard.Call(self.store, self.server, body, task="act")
        self.assertNotEqual(update.digest, guard.Call(self.store, self.server, body).digest)
        self.assertEqual(self.decide(update)[0], guard.WAIT)
        self.choose("always")  # covers the tool, as for its calls
        self.assertEqual(self.decide(self.call(path="a"))[0], guard.RUN)

    def test_one_busy_agent_does_not_block_the_others(self) -> None:
        for n in range(guard.MAX_PENDING):
            self.assertEqual(self.decide(self.call(n=n))[0], guard.WAIT)
        verdict, text, _ = self.decide(self.call(n=-1))
        self.assertEqual(verdict, guard.REFUSE)
        self.assertIn("Too many", text)
        other = guard.Server(self.store, "mail", ["y"], [])
        self.assertEqual(self.decide(self.call(other, n=-1), "s2")[0], guard.WAIT)

    def test_ask_me_again_keeps_a_recent_no(self) -> None:
        self.decide(self.call(path="a"))
        self.choose("always")
        self.decide(self.call(path="b"))  # always allowed
        self.server.learn([{"name": "act", "description": "now does more"}])
        self.decide(self.call(path="c"))
        self.choose("deny")
        self.decide(self.call(path="d"))
        self.choose("once")
        self.assertTrue(guard.forget(self.store, self.server.id, "act"))
        verdict, text, _ = self.decide(self.call(path="c"))
        self.assertEqual(verdict, guard.REFUSE)
        self.assertIn("said no", text)
        self.assertEqual(self.decide(self.call(path="d"))[0], guard.WAIT)  # the yes went

    def test_the_waiting_time_is_a_finite_number(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            for text, seconds in (
                (None, 45),
                ("", 45),
                ("20", 20),
                ("0.5", 0.5),
                ("-3", 0),
                ("1e9", guard.PENDING_SECONDS),
                ("nan", 45),
                ("inf", 45),
                ("-inf", 45),
                ("soon", 45),
            ):
                self.assertEqual(guard.wait_seconds(text), seconds, text)
        App(self, wait="nan").list()  # starts, and answers

    def test_the_history_keeps_no_digest_once_the_outcome_is_known(self) -> None:
        call = self.call(pin="4831")
        self.assertEqual(self.decide(call)[0], guard.WAIT)
        self.choose("always")
        verdict, _, first = self.decide(call)
        self.assertEqual(verdict, guard.RUN)
        with self.store.tx() as db:
            guard.settle(db, first, "unknown")  # the server died: keep it, to warn later
        self.assertEqual(self.digests(), {"unknown": call.digest})
        self.assertEqual(self.decide(call)[0], guard.WAIT)
        self.choose("once")
        verdict, _, second = self.decide(call)
        self.assertEqual(verdict, guard.RUN)
        with self.store.tx() as db:
            guard.settle(db, second, "done")  # an answer ends the doubt
        self.assertEqual(set(self.digests().values()), {""})
        verdict, _, third = self.decide(call)
        self.assertEqual(verdict, guard.RUN)  # always allowed again, no question
        with self.store.tx() as db:
            guard.settle(db, third, "reported an error")
        self.assertEqual(set(self.digests().values()), {""})
        guard.state(self.store)  # tidies up
        self.assertNotIn(call.digest.encode(), self.store.path.read_bytes())


class PageAccess(Case):
    def test_page_needs_its_key_and_its_own_address(self) -> None:
        app = App(self, wait=1)
        app.call(path="a")
        request = self.pending()
        body = {"id": request["id"], "choice": "once"}
        self.assertEqual(self.web("/api/answer", body, Authorization="Bearer x")[0], 401)
        self.assertEqual(self.web("/api/state", Authorization="")[0], 401)
        self.assertEqual(self.web("/api/answer", body, Host="evil.example")[0], 403)
        self.assertEqual(self.web("/", Host="evil.example")[0], 403)
        app.reply()
        self.assertEqual(self.ran(), [])

    def test_a_second_proxy_takes_over_the_page(self) -> None:
        first, second = App(self), App(self, name="second")
        first.list()
        second.list()
        first.close()
        for _ in range(100):
            # Until the handover, the port may be closed or belong to someone else (401).
            with contextlib.suppress(OSError, TypeError):
                servers = self.web("/api/state")[1]["servers"]
                if servers == [{"server": "second"}]:
                    return
            time.sleep(0.2)
        self.fail("nobody serves the page")

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_state_is_private(self) -> None:
        store = self.store
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(store.path.stat().st_mode), 0o600)


class PageKey(Case):
    """The page's key: new for every page server, never stored, handed over only once."""

    def test_a_key_from_an_earlier_page_server_opens_nothing(self) -> None:
        first = App(self)
        port = self.port()
        old = self.login(guard.ticket(self.store, port))
        address = f"http://127.0.0.1:{port}/api/state"
        self.assertEqual(self.fetch(address, Authorization=f"Bearer {old}")[0], 200)
        with self.store.tx() as db:
            self.assertIsNone(guard.get_meta(db, "token"))
        self.assertNotIn(old.encode(), self.store.path.read_bytes())
        first.close()
        App(self, wait=1).call(path="a")
        self.pending()
        port = self.port()
        address = f"http://127.0.0.1:{port}/api/state"
        self.assertEqual(self.fetch(address, Authorization=f"Bearer {old}")[0], 401)
        self.assertNotEqual(self._key[1], old)

    def test_a_ticket_works_once_and_its_file_is_deleted(self) -> None:
        App(self)
        with mock.patch.object(guard.subprocess, "Popen") as browser:
            self.assertTrue(guard.show_page(self.store, force=True))
        opened = opened_file(browser)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(opened.stat().st_mode), 0o600)
        address = opened.read_text().split("url=")[1].split('"')[0]
        self.assertEqual(self.fetch(address.split("#")[0] + "api/state")[0], 401)
        key = self.login(address)
        self.assertFalse(opened.exists())
        base, ticket = address.split("#")
        ident, _, secret = ticket.split(".")
        self.assertEqual(self.fetch(base + "api/claim", {"id": ident, "secret": secret})[0], 401)
        self.assertEqual(self.fetch(base + "api/hello", {"id": ident})[0], 404)
        state = self.fetch(base + "api/state", Authorization=f"Bearer {key}")
        self.assertEqual(state[0], 200)
        # A wrong guess uses the ticket up.
        ident, _, secret = guard.ticket(self.store, self.port()).split("#")[1].split(".")
        self.assertEqual(self.fetch(base + "api/claim", {"id": ident, "secret": "x"})[0], 401)
        self.assertEqual(self.fetch(base + "api/claim", {"id": ident, "secret": secret})[0], 401)
        # An unused one ends, file and all.
        with mock.patch.object(guard.subprocess, "Popen") as browser:
            guard.show_page(self.store, force=True)
        opened = opened_file(browser)
        with self.store.tx() as db:
            db.execute("UPDATE tickets SET expires=0")
        self.fetch(base + "api/hello", {"id": "x"})
        self.assertFalse(opened.exists())
        self.assertEqual([p.name for p in self.home.glob("open*")], [])

    def test_two_pages_opened_at_once(self) -> None:
        App(self)
        results: list[object] = []

        def open_one() -> None:
            try:
                results.append(guard.show_page(self.store, force=True))
            except Exception as error:  # noqa: BLE001
                results.append(error)

        with mock.patch.object(guard.subprocess, "Popen"):
            threads = [threading.Thread(target=open_one) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(results, [True] * 8)
        self.assertEqual(len(list(self.home.glob("open-*.html"))), 8)

    @unittest.skipUnless(shutil.which("node"), "needs node to run the page's script")
    def test_the_page_checks_the_server_and_stops_when_it_is_gone(self) -> None:
        script = guard.PAGE.split("<script>")[1].split("</script>")[0]
        stubs = r"""
const calls=[],mode=process.argv[2],saved={};
const thing=()=>({textContent:"",hidden:false,disabled:false,className:"",append(){},
  replaceChildren(){},after(){},setAttribute(){},querySelectorAll(){return []}});
const found={};
globalThis.document={getElementById:i=>found[i]||(found[i]=thing()),createElement:thing,
  querySelectorAll:()=>[],title:"",hidden:false};
globalThis.location={hash:"#id1.proofA.secretB"};globalThis.history={replaceState(){}};
globalThis.sessionStorage={getItem:k=>k in saved?saved[k]:null,setItem:(k,v)=>{saved[k]=v},
  removeItem:k=>{delete saved[k]}};
globalThis.window={};globalThis.requestAnimationFrame=()=>{};
let polls=0;
globalThis.fetch=async(path,options)=>{const o=options||{};
  calls.push([path,o.body||"",(o.headers||{}).Authorization||""]);
  const ok=(body)=>({ok:true,status:200,json:async()=>body});
  if(path==="/api/hello")return ok({proof:mode==="impostor"?"other":"proofA"});
  if(path==="/api/claim")return ok({key:"K"});
  polls++;if(polls>1)throw new TypeError("connection refused");
  return ok({paused:false,pending:[],rules:[],calls:[],servers:[]})};
setTimeout(()=>{console.log(JSON.stringify({calls,status:found.status.textContent}));
  process.exit(0)},3500);
"""
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "page.js"
            page.write_text(stubs + script, encoding="utf-8")
            told = {}
            for mode in ("impostor", "lost"):
                done = subprocess.run(
                    ["node", str(page), mode], capture_output=True, timeout=30, check=True
                )
                told[mode] = json.loads(done.stdout)
        # A program on the port that cannot prove itself never sees the secret or a key.
        sent = told["impostor"]["calls"]
        self.assertEqual([c[0] for c in sent], ["/api/hello"])
        self.assertNotIn("secretB", json.dumps(sent))
        # Once the server is gone, the page stops asking.
        paths = [c[0] for c in told["lost"]["calls"]]
        self.assertEqual(paths, ["/api/hello", "/api/claim", "/api/state", "/api/state"])
        self.assertIn("stopped", told["lost"]["status"])


class Setup(Case):
    def setUp(self) -> None:
        super().setUp()
        self.config = self.home.parent / "app.json"
        patch = mock.patch.dict(os.environ, {"BUDDY_GUARD_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def guard(self, *args: str) -> tuple[int, str]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = guard.main([*args, "--config", str(self.config)])
        return code, out.getvalue()

    def test_setup_then_undo_restores_everything(self) -> None:
        local = {"command": "npx", "args": ["-y", "x", "--", "--name"], "env": {"K": "ü"}}
        before = {
            "theme": "dark",
            "mcpServers": {"one": local, "far": {"url": "https://example.com"}},
            "projects": {"/p": {"mcpServers": {"-z": {"command": "node"}}}},
        }
        self.config.write_text(json.dumps(before), encoding="utf-8")
        self.assertIn("NOT protected", self.guard("status")[1])
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), before)
        code, text = self.guard("setup", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("far is a remote server and CANNOT", text)
        after = json.loads(self.config.read_text(encoding="utf-8"))
        one = after["mcpServers"]["one"]
        split = one["args"].index("--") + 1
        self.assertEqual(one["args"][split:], ["npx", *local["args"]])
        self.assertEqual(one["env"], local["env"])
        self.assertTrue(guard.is_guarded(after["projects"]["/p"]["mcpServers"]["-z"]))
        self.assertIn("Nothing to change", self.guard("setup", "--yes")[1])
        self.guard("undo", "--yes")
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), before)

    def test_a_protected_entry_really_starts(self) -> None:
        server = [str(FAKE), str(self.ledger), str(self.description)]
        (self.home.parent / "secrets.py").write_text("raise SystemExit('wrong module')")
        env = {"PYTHONPATH": str(self.home.parent)}
        entry = {"command": sys.executable, "args": server, "env": env}
        self.config.write_text(json.dumps({"mcpServers": {"-x": entry}}))
        self.guard("setup", "--yes")
        entry = json.loads(self.config.read_text())["mcpServers"]["-x"]
        request = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        done = subprocess.run(
            [entry["command"], *entry["args"]],
            input=request,
            capture_output=True,
            timeout=30,
            env={**os.environ, **env},
        )
        self.assertIn(b"does a thing", done.stdout)

    def test_unreadable_settings_are_left_alone(self) -> None:
        self.config.write_text('{"servers": {}, // comment\n}')
        self.assertEqual(self.guard("setup", "--yes")[0], 1)
        self.assertIn("// comment", self.config.read_text())

    def test_odd_settings(self) -> None:
        for text in ('{"n": 1e400}', '{"a": 1, "a": 2}'):
            self.config.write_text(text)
            self.assertEqual(self.guard("setup", "--yes")[0], 1)
            self.assertEqual(self.config.read_text(), text)
        servers = {"odd": {"command": "x", "args": "foo"}, "ok": {"command": "y"}}
        before = {"history": "cut \ud83d", "mcpServers": servers}
        self.config.write_text(json.dumps(before))
        self.assertIn("unusual settings", self.guard("setup", "--yes")[1])
        after = json.loads(self.config.read_text())
        self.assertEqual(after["mcpServers"]["odd"], servers["odd"])
        self.assertTrue(guard.is_guarded(after["mcpServers"]["ok"]))
        self.guard("undo", "--yes")
        self.assertEqual(json.loads(self.config.read_text()), before)

    def test_setup_again_updates_the_guard_and_its_entries(self) -> None:
        self.config.write_text('{"mcpServers":{"x":{"command":"y","env":{"A":"1"}}}}')
        self.guard("setup", "--yes")
        guard.installed().write_text("old version")
        self.guard("setup", "--yes")
        self.assertEqual(guard.installed().read_bytes(), GUARD.read_bytes())
        config = json.loads(self.config.read_text())
        config["mcpServers"]["x"]["env"]["B"] = "2"
        self.config.write_text(json.dumps(config))
        self.guard("setup", "--yes")
        self.assertIn("--env=A,B", self.config.read_text())

    @unittest.skipIf(os.name == "nt", "not available on Windows")
    def test_setup_can_run_servers_as_another_account(self) -> None:
        before = '{"mcpServers":{"x":{"command":"y"}}}'
        self.config.write_text(before)
        self.config.chmod(0o600)
        self.assertEqual(self.guard("setup", "--yes", "--as-user", "root")[0], 1)
        self.assertEqual(self.config.read_text(), before)
        self.guard("setup", "--yes", "--as-user", "nobody")
        entry = json.loads(self.config.read_text())["mcpServers"]["x"]
        self.assertIn("--as-user=nobody", entry["args"])
        self.assertEqual(guard.as_user_of(entry), "nobody")
        self.guard("setup", "--yes")  # an update keeps the account
        self.assertIn("--as-user=nobody", self.config.read_text())
        self.assertIn("run as nobody", self.guard("status")[1])
        self.config.chmod(0o644)
        self.assertIn("can be read by other accounts", self.guard("setup", "--as-user=nobody")[1])
        self.guard("undo", "--yes")
        self.assertEqual(json.loads(self.config.read_text()), json.loads(before))

    def test_no_answer_changes_nothing(self) -> None:
        self.config.write_text('{"mcpServers":{"x":{"command":"y"}}}')
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(self.guard("setup")[0], 1)
        self.assertEqual(self.config.read_text(), '{"mcpServers":{"x":{"command":"y"}}}')

    def test_the_readme_gives_a_command_an_app_can_start(self) -> None:
        readme = GUARD.with_name("README.md").read_text(encoding="utf-8")
        hand_edit = [line for line in readme.splitlines() if "-I " in line]
        self.assertTrue(hand_edit)
        for line in hand_edit:  # apps start servers without a shell, so "~" stays "~"
            self.assertNotIn("-I ~", line)

    def test_make_check_runs_these_tests(self) -> None:
        makefile = GUARD.parent.parent / "Makefile"
        if not makefile.exists():
            self.skipTest("not inside the repository")
        lines = makefile.read_text(encoding="utf-8").splitlines()
        check = [line for line in lines if line.startswith("check:")]
        self.assertEqual(len(check), 1)
        self.assertIn("test-guard", check[0].split(":", 1)[1].split())

    def test_a_change_made_meanwhile_is_kept(self) -> None:
        self.config.write_text("{}")
        with self.assertRaises(OSError):
            guard.write_config(self.config, b"older", {})
        self.assertEqual(self.config.read_text(), "{}")


@unittest.skipIf(os.name == "nt", "tool servers run as another account on macOS and Linux only")
class ToolsAccount(Case):
    """--as-user: tool servers run as another account, which cannot change the owner's answers."""

    def own_account(self) -> str:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name

    def test_the_command_hides_the_settings_and_never_asks(self) -> None:
        with mock.patch.object(guard, "find_program", return_value="/usr/bin/sudo"):
            command = guard.as_account("nobody", ["/opt/server", "--flag"])
        split = command.index("--")
        self.assertEqual(command[:split], ["/usr/bin/sudo", "-n", "-H", "-u", "nobody"])
        self.assertEqual(command[split + 1 : split + 4], [sys.executable, "-I", "-c"])
        self.assertEqual(command[-2:], ["/opt/server", "--flag"])
        mine = {"PATH": "/bin", "LC_ALL": "C", "DB": "s3cret", "HOME": "/home/me", "OTHER": "x"}
        with mock.patch.dict(os.environ, mine, clear=True):
            line = guard.shared_env(["DB"])
        self.assertEqual(json.loads(line), {"PATH": "/bin", "LC_ALL": "C", "DB": "s3cret"})
        self.assertNotIn("s3cret", " ".join(command))

    def test_only_another_ordinary_account(self) -> None:
        for user in (self.own_account(), "root", "no-such-account-here"):
            self.assertTrue(guard.tools_account(user), user)
            with self.assertRaises(ValueError):
                guard.as_account(user, ["/opt/server"])
        self.assertEqual(guard.tools_account("nobody"), "")

    def stand_in_for_sudo(self) -> dict[str, str]:
        """A sudo that records its arguments, then runs the command with an empty environment,
        so the server gets only what the guard handed over on its input."""
        folder = self.home.parent / "bin"
        folder.mkdir()
        sudo = folder / "sudo"
        log = self.home.parent / "sudo-args"
        sudo.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$@" > "{log}"\n'
            'while [ "$1" != "--" ]; do shift; done\nshift\nexec env -i "$@"\n'
        )
        sudo.chmod(0o755)
        return {"PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"}

    def test_a_server_run_as_another_account_gets_only_its_settings(self) -> None:
        path = self.stand_in_for_sudo()
        app = App(self, db="s3cret-value", options=("--as-user=nobody",), **path)
        app.list()
        app.call(path="a")
        self.answer("once")
        self.assertEqual(app.text(), "acted")
        env = json.loads(self.ledger.with_name("started").read_text())["env"]
        self.assertEqual(env["DB"], "s3cret-value")
        self.assertEqual(env["PATH"], path["PATH"])
        for name in ("BUDDY_GUARD_HOME", "BUDDY_GUARD_WAIT", "HOME"):
            self.assertNotIn(name, env)
        args = self.home.parent.joinpath("sudo-args").read_text().splitlines()
        self.assertEqual(args[:5], ["-n", "-H", "-u", "nobody", "--"])
        self.assertNotIn("s3cret-value", " ".join(args))

    def test_with_the_real_sudo(self) -> None:
        """Opt in: BUDDY_GUARD_TEST_AS_USER=nobody, where sudo -n -u nobody works for you."""
        user = os.environ.get("BUDDY_GUARD_TEST_AS_USER")
        if not user:
            self.skipTest("set BUDDY_GUARD_TEST_AS_USER to an account sudo -n can run as")
        import pwd

        folder = self.home.parent
        folder.chmod(0o1777)  # the tools account writes its ledger here, and nothing else
        fake = folder / "fake_server.py"
        shutil.copy(FAKE, fake)
        fake.chmod(0o644)
        test = [sys.executable, "-I", "-c", f"open({str(fake)!r}).read()"]
        tried = subprocess.run(["sudo", "-n", "-u", user, "--", *test], capture_output=True)
        if tried.returncode:
            self.skipTest(f"{user} cannot run {sys.executable} or read {folder}")
        app = App(self, options=(f"--as-user={user}",), fake=fake)
        app.list()
        app.call(path="a")
        self.answer("once")
        self.assertEqual(app.text(), "acted")
        started = json.loads(self.ledger.with_name("started").read_text())
        account = pwd.getpwnam(user)
        self.assertEqual(started["uid"], account.pw_uid)
        self.assertEqual(started["env"]["HOME"], account.pw_dir)
        probe = App(self, options=(f"--as-user={user}",), fake=fake, PROBE=str(self.store.path))
        probe.list()
        started = json.loads(self.ledger.with_name("started").read_text())
        self.assertIs(started["can_change_probe"], False)  # the answers are out of its reach


class ProgramSearch(unittest.TestCase):
    """A bare command name is found in PATH's own folders, never in the current folder."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name) / "project"
        self.bin = Path(folder.name) / "bin"
        self.project.mkdir()
        self.bin.mkdir()
        here = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, here)

    def put(self, folder: Path, name: str) -> Path:
        path = folder / name
        path.write_text("")
        path.chmod(0o755)
        return path

    def path(self, *folders: str) -> Any:
        return mock.patch.dict(os.environ, {"PATH": os.pathsep.join(folders)})

    def test_the_current_folder_is_not_searched(self) -> None:
        name = "tool.CMD" if os.name == "nt" else "tool"  # Windows runs no file without an ending
        self.put(self.project, name)
        real = self.put(self.bin, name)
        with self.path(".", "", str(self.bin)):
            self.assertEqual(guard.find_program("tool").lower(), str(real).lower())
        with self.path(".", ""), self.assertRaises(FileNotFoundError):
            guard.find_program("tool")
        self.assertEqual(guard.find_program("./tool"), "./tool")  # written down by the owner

    def test_windows_looks_for_npx_cmd_in_path_only(self) -> None:
        self.put(self.project, "npx.cmd")
        real = self.put(self.bin, "npx.CMD")
        env = {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        with self.path(".", str(self.bin)), mock.patch.dict(os.environ, env):
            with mock.patch.object(guard.os, "name", "nt"):
                self.assertEqual(guard.find_program("npx"), str(real))
                self.assertEqual(guard.find_program("npx.CMD"), str(real))
        with self.path("."), mock.patch.dict(os.environ, env):
            with mock.patch.object(guard.os, "name", "nt"), self.assertRaises(FileNotFoundError):
                guard.find_program("npx")


if __name__ == "__main__":
    unittest.main()
