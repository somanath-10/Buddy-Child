#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 somanath-10. Licence: https://github.com/somanath-10/Buddy-Child/blob/main/LICENSE
"""Buddy Guard: ask a person before an AI agent acts.

It sits between an AI app and its MCP tool servers (stdio). Every tool call waits for the
owner unless the owner has already said "always allow" for that exact tool. One file, Python
3.9+, standard library only, nothing sent anywhere.

    python3 buddy_guard.py demo      try it, nothing to configure
    python3 buddy_guard.py setup     protect the AI apps on this computer
    python3 buddy_guard.py undo      put their settings back
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import math
import os
import queue
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

VERSION = "0.1.0"
PORT = 8717
PENDING_SECONDS = 600  # an unanswered request disappears
APPROVAL_SECONDS = 300  # an approval not used by then is void
DENIAL_SECONDS = 300  # an identical retry is refused without asking again
STALE_SECONDS = 30  # a proxy silent for this long is treated as gone
KEEP_SECONDS = 90 * 86400
MAX_REVIEW_CHARS = 200_000  # more than a person can review is refused
MAX_PENDING = 50  # for each app's connection to a server, so one agent cannot block the rest
WAIT_SECONDS = 45.0  # how long a call waits for the owner before the agent is told to wait
TICKET_SECONDS = 300  # a one-time address to the page works this long

# These ask a server for information and are meant to change nothing, so they are passed on.
# Everything else a client may send is refused, so a future method cannot slip past the gate.
PASS_METHODS = frozenset(
    """initialize ping server/discover tools/list prompts/list prompts/get resources/list
    resources/read resources/templates/list resources/subscribe resources/unsubscribe
    subscriptions/listen completion/complete logging/setLevel tasks/get tasks/list
    tasks/result tasks/cancel""".split()
)
# These make a server act: a tool call, and more input for a tool call already running as a
# task. Both wait for the owner.
GATED_METHODS = frozenset(("tools/call", "tasks/update"))
# Asking about a task, or stopping it, carries only these fields. Anything more could be input
# for the task, which must go through tasks/update and the owner.
TASK_FIELDS = {
    "tasks/get": frozenset(("taskId", "_meta")),
    "tasks/result": frozenset(("taskId", "_meta")),
    "tasks/cancel": frozenset(("taskId", "_meta")),
    "tasks/list": frozenset(("cursor", "_meta")),
}
# How a task's status ends a call in the history. A cancelled task may have done part of its
# work, so its outcome is unknown.
TASK_OUTCOMES = {"completed": "done", "failed": "reported an error", "cancelled": "unknown"}
# What a tool server may ask of the app. The app shows its own prompts for these. Anything else
# a server asks is answered "not found" here and never reaches the app.
SERVER_METHODS = frozenset(
    """ping roots/list sampling/createMessage elicitation/create tasks/get tasks/list
    tasks/result tasks/cancel""".split()
)

ENVELOPE = frozenset("jsonrpc id method params result error".split())
CALL_KEYS = frozenset("name arguments _meta inputResponses requestState task".split())
# _meta fields that apps change on every try of the same call. They are passed on, but an
# approval does not depend on them; every other _meta field is shown and must match exactly.
RETRY_META = frozenset(
    """progressToken traceparent tracestate baggage claudecode/toolUseId
    io.modelcontextprotocol/related-task""".split()
)

Json = dict[str, Any]


def home() -> Path:
    return Path(os.environ.get("BUDDY_GUARD_HOME") or Path.home() / ".buddy-guard")


def warn(text: str) -> None:
    print(f"buddy-guard: {text}", file=sys.stderr, flush=True)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fold(key: str) -> str:
    """A key as a lenient decoder may read it: letter case and compatibility forms ignored."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", key).casefold())


def wait_seconds(text: str | None) -> float:
    """BUDDY_GUARD_WAIT, kept between 0 and PENDING_SECONDS. "nan" or "inf" would mean that the
    call is never answered, so anything that is not a finite number gives the default."""
    try:
        value = float(text or WAIT_SECONDS)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        warn(f"BUDDY_GUARD_WAIT={visible(str(text))[:40]} is not a number of seconds; using 45")
        return WAIT_SECONDS
    return min(max(value, 0.0), float(PENDING_SECONDS))


def lookalike(keys: object, known: frozenset[str]) -> bool:
    """Some servers ignore letter case in keys, so "Name" could override the "name" shown."""
    folded = {fold(k) for k in known}
    return any(k not in known and fold(k) in folded for k in map(str, iter(keys)))  # type: ignore[call-overload]


def collides(value: object) -> bool:
    """Two keys of one object, at any depth, that a lenient decoder could take for one: the
    owner would see both, and the server might act on either."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if len({fold(str(k)) for k in item}) != len(item):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def visible(text: str, *, newlines: bool = False) -> str:
    """Spell out characters that could hide or reorder what the owner is approving."""
    return "".join(
        c
        if c == " "
        or (c == "\n" and newlines)
        or (unicodedata.category(c) not in HIDDEN and ord(c) not in BLANK)
        else f"\\u{{{ord(c):x}}}"
        for c in text
    )


HIDDEN = {"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp", "Zs"}
# Characters that are formally letters, marks or symbols but draw nothing.
BLANK = {0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0}
BLANK.update(range(0x180B, 0x1810), range(0xFE00, 0xFE10), range(0xE0100, 0xE01F0))


# --------------------------------------------------------------------------- shared state


class Store:
    """SQLite shared by every proxy of this user. Call arguments live here only while waiting."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(root, 0o700)
        self.path = root / "guard.db"
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with self.tx() as db:
            for statement in SCHEMA:
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO meta VALUES ('key', ?)", (secrets.token_urlsafe(32),))
            # Older versions kept one page key here for good. Each page server now makes its own.
            db.execute("DELETE FROM meta WHERE name='token'")
            # Older versions kept every call's digest for 90 days.
            db.execute(
                f"""UPDATE calls SET digest='' WHERE outcome='unknown' AND digest<>'' AND EXISTS
                   (SELECT 1 FROM calls AS later WHERE later.digest=calls.digest AND
                   later.started>calls.started AND later.outcome IN ({ANSWERED}))"""
            )
            db.execute(
                "UPDATE calls SET digest='' WHERE outcome NOT IN ('running','unknown')"
                " AND digest<>''"
            )
        forget_file(root / "open.html")  # and older versions left this behind, key and all

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    def digest(self, value: object) -> str:
        """Ties a call to its approval. The key is in this same file, so anyone who can read it
        can test guesses of short arguments against a digest: the history keeps one only for a
        call whose outcome is not known yet (see settle)."""
        with self.tx() as db:
            key = str(get_meta(db, "key"))
        return hmac.new(key.encode(), canonical(value).encode(), hashlib.sha256).hexdigest()


SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, server TEXT, seen REAL)",
    """CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, digest TEXT, session TEXT,
       server_id TEXT, server TEXT, tool TEXT, definition TEXT, description TEXT, args TEXT,
       note TEXT, status TEXT, created REAL, decided REAL)""",
    """CREATE TABLE IF NOT EXISTS rules (server_id TEXT, tool TEXT, server TEXT, folder TEXT,
       definition TEXT, effect TEXT, created REAL, PRIMARY KEY (server_id, tool))""",
    """CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, session TEXT, digest TEXT,
       server TEXT, tool TEXT, arg_names TEXT, decision TEXT, outcome TEXT,
       started REAL, ended REAL)""",
    "CREATE INDEX IF NOT EXISTS calls_digest ON calls (digest, started)",
    # One-time ways into the page. Only a hash of the part that unlocks it is kept.
    """CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, proof TEXT, hash TEXT,
       file TEXT, expires REAL)""",
)


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def forget_file(path: object) -> None:
    if path:
        with contextlib.suppress(OSError):
            os.unlink(str(path))


ANSWERED = "'done','reported an error','asked for more'"  # the server answered these calls


def settle(db: sqlite3.Connection, call_id: str, outcome: str) -> None:
    """Records how a call ended. Its digest stays only while nobody knows whether it ran, so the
    owner can be warned before it runs again; an answer from the server ends that doubt for
    earlier tries of the same call too."""
    row = db.execute("SELECT digest FROM calls WHERE id=?", (call_id,)).fetchone()
    db.execute("UPDATE calls SET outcome=?, ended=? WHERE id=?", (outcome, time.time(), call_id))
    if row is None or outcome == "unknown":
        return
    if outcome == "not run":
        db.execute("UPDATE calls SET digest='' WHERE id=?", (call_id,))
    else:
        query = "UPDATE calls SET digest='' WHERE digest=? AND outcome IN ('unknown',{})"
        db.execute(query.format(ANSWERED), (row[0],))


def get_meta(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
    return None if row is None else str(row[0])


def set_meta(db: sqlite3.Connection, name: str, value: object) -> None:
    db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, str(value)))


def tidy(db: sqlite3.Connection, now: float) -> None:
    db.execute(
        "UPDATE requests SET status='expired', args='' WHERE status='pending' AND created<?",
        (now - PENDING_SECONDS,),
    )
    db.execute(
        "UPDATE requests SET status='expired' WHERE status='approved' AND decided<?",
        (now - APPROVAL_SECONDS,),
    )
    # The proxy vanished between sending and hearing back: nobody knows whether it happened.
    db.execute(
        """UPDATE calls SET outcome='unknown' WHERE outcome='running' AND session NOT IN
           (SELECT id FROM sessions WHERE seen>=?)""",
        (now - STALE_SECONDS,),
    )
    # A request needs its digest only while it can still decide a call.
    db.execute(
        """UPDATE requests SET digest='' WHERE digest<>'' AND (status IN
           ('used','expired','withdrawn') OR (status='denied' AND decided<?))""",
        (now - DENIAL_SECONDS,),
    )
    db.execute("DELETE FROM sessions WHERE seen<?", (now - 86400,))
    db.execute("DELETE FROM requests WHERE created<?", (now - 86400,))
    db.execute("DELETE FROM calls WHERE started<?", (now - KEEP_SECONDS,))
    for row in db.execute("SELECT file FROM tickets WHERE expires<?", (now,)).fetchall():
        forget_file(row[0])
    db.execute("DELETE FROM tickets WHERE expires<?", (now,))


# --------------------------------------------------------------------------- the decision


class Call:
    """One tool call, reduced to what the owner decides about. With task, the tool whose call
    runs as a task: the params are then those of tasks/update, more input for that task."""

    def __init__(self, store: Store, server: Server, params: Json, task: str = "") -> None:
        self.tool = task or str(params["name"])
        body = {k: v for k, v in params.items() if k != "_meta"}
        meta = {k: v for k, v in (params.get("_meta") or {}).items() if k not in RETRY_META}
        if meta:  # a server may act on these too, so they are shown and bound like arguments
            body["_meta"] = meta
        known = server.tools.get(self.tool)
        self.definition = known[0] if known else ""
        self.description = known[1] if known else ""
        self.server = server
        self.note = ""
        if task:
            shown: object = body
            self.arg_names = "more input for its running task"
            self.note = (
                "This tool is already running as a task. The agent wants to give it more input, "
                "and the task goes on with what is shown here."
            )
            # Never the same digest as a tool call, so one answer cannot stand for the other.
            bound: list[object] = [server.id, self.definition, "tasks/update", body]
        else:
            arguments = body.get("arguments", {})
            extra = {k: v for k, v in body.items() if k not in ("name", "arguments")}
            shown = {"arguments": arguments, **extra} if extra else arguments
            names = arguments if isinstance(arguments, dict) else {}
            self.arg_names = visible(", ".join(map(str, names)))[:200]
            bound = [server.id, self.definition, body]
        self.args = visible(json.dumps(shown, indent=2, ensure_ascii=False), newlines=True)
        self.digest = store.digest(bound)


class Server:
    def __init__(self, store: Store, name: str, command: list[str], env: list[str]) -> None:
        self.name = visible(name)
        self.folder = os.getcwd()
        # "Always allow" must not carry over to another folder's "python server.py", or from
        # the test database to the real one when only an environment setting differs.
        settings = {key: os.environ.get(key) for key in env}
        self.id = store.digest([name, command, self.folder, settings])
        self.tools: dict[str, tuple[str, str]] = {}

    def learn(self, tools: object) -> None:
        for tool in tools if isinstance(tools, list) else []:
            if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                try:
                    definition = hashlib.sha256(canonical(tool).encode()).hexdigest()
                except ValueError:  # NaN: not valid JSON, so never "always allow" it
                    definition = ""
                description = visible(str(tool.get("description") or ""))[:2000]
                self.tools[tool["name"]] = (definition, description)


RUN, REFUSE, WAIT = "run", "refuse", "wait"


def record_call(
    db: sqlite3.Connection, session: str, call: Call, call_id: str, decision: str, outcome: str
) -> None:
    now = time.time()
    db.execute(
        "INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            call_id,
            session,
            call.digest if outcome == "running" else "",
            call.server.name,
            call.tool,
            call.arg_names,
            decision,
            outcome,
            now,
            None if outcome == "running" else now,
        ),
    )


def decide(store: Store, session: str, call: Call, call_id: str) -> tuple[str, str]:
    """One atomic step. RUN is returned only after the attempt is on record."""
    now = time.time()
    with store.tx() as db:
        tidy(db, now)

        def record(decision: str, outcome: str) -> None:
            record_call(db, session, call, call_id, decision, outcome)

        def refuse(decision: str, text: str) -> tuple[str, str]:
            record(decision, "not run")
            return REFUSE, text

        if get_meta(db, "paused") == "1":
            return refuse("paused", "The owner has paused all tools. Nothing was done.")
        rule = db.execute(
            "SELECT * FROM rules WHERE server_id=? AND tool=?", (call.server.id, call.tool)
        ).fetchone()
        if rule is not None and rule["effect"] == "block":
            return refuse("blocked", "The owner has blocked this tool. Nothing was done.")

        latest = db.execute(
            "SELECT id, status, decided FROM requests WHERE digest=? ORDER BY created DESC LIMIT 1",
            (call.digest,),
        ).fetchone()
        status = None if latest is None else latest["status"]
        if status == "approved":
            db.execute("UPDATE requests SET status='used' WHERE id=?", (latest["id"],))
            record("approved by you", "running")
            return RUN, ""
        if status == "denied" and latest["decided"] > now - DENIAL_SECONDS:
            return refuse(
                "denied by you",
                "The owner said no to this action. Nothing was done. Do not retry it or look for "
                "another way to do it; ask the owner what they want instead.",
            )
        if status == "pending":
            return WAIT, ""

        last = db.execute(
            "SELECT outcome FROM calls WHERE digest=? AND decision NOT IN "
            "('paused','blocked','denied by you','too large','not answered','too many') "
            "ORDER BY started DESC LIMIT 1",
            (call.digest,),
        ).fetchone()
        uncertain = last is not None and last["outcome"] == "unknown"
        allowed = rule is not None and rule["effect"] == "allow"
        same = allowed and bool(call.definition) and rule["definition"] == call.definition
        if same and not uncertain:
            record("always allowed", "running")
            return RUN, ""

        if len(call.args) > MAX_REVIEW_CHARS:
            return refuse("too large", "This call is too large for a person to review. Split it.")
        query = "SELECT count(*) FROM requests WHERE status='pending' AND session=?"
        waiting = db.execute(query, (session,)).fetchone()[0]
        if waiting >= MAX_PENDING:
            return refuse("too many", "Too many actions are already waiting for the owner.")
        notes = [call.note] if call.note else []
        if uncertain:
            notes.append(
                "This exact action was sent before and no answer came back. It may already have "
                "happened. Check before you allow it again."
            )
        elif allowed and not call.definition:
            notes.append(
                "You chose “always allow” for this tool, but Buddy Guard cannot check that it is "
                "unchanged: this app has not listed its tools yet."
            )
        elif allowed:
            notes.append("The description of this tool has changed since you chose “always allow”.")
        note = " ".join(notes)
        db.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,'pending',?,NULL)",
            (
                secrets.token_hex(8),
                call.digest,
                session,
                call.server.id,
                call.server.name,
                call.tool,
                call.definition,
                call.description,
                call.args,
                note,
                now,
            ),
        )
        return WAIT, ""


def stop_waiting(db: sqlite3.Connection, server_id: str, tool: str, status: str) -> None:
    """Settles what still waits or may still run. A recent "no" stays as it is: lifting it would
    let the agent ask again at once."""
    db.execute(
        """UPDATE requests SET status=?, decided=?, args='' WHERE server_id=? AND tool=?
           AND status IN ('pending','approved')""",
        (status, time.time(), server_id, tool),
    )


def forget(store: Store, server_id: str, tool: str) -> bool:
    """For "Ask me again": the standing choice goes, and so does any yes not used yet."""
    with store.tx() as db:
        query = "DELETE FROM rules WHERE server_id=? AND tool=?"
        done = db.execute(query, (server_id, tool)).rowcount == 1
        stop_waiting(db, server_id, tool, "withdrawn")
    return done


def answer(store: Store, request_id: str, choice: str) -> bool:
    """The owner's click. Applies to one stored request, never to whatever is newest."""
    now = time.time()
    with store.tx() as db:
        tidy(db, now)
        row = db.execute(
            "SELECT * FROM requests WHERE id=? AND status='pending'", (request_id,)
        ).fetchone()
        if row is None or choice not in ("once", "always", "deny", "block"):
            return False
        if choice == "always" and not row["definition"]:
            return False
        yes = choice in ("once", "always")
        db.execute(
            "UPDATE requests SET status=?, decided=?, args='' WHERE id=?",
            ("approved" if yes else "denied", now, request_id),
        )
        if choice == "block":
            stop_waiting(db, row["server_id"], row["tool"], "denied")
        if choice in ("always", "block"):
            folder = get_meta(db, "folder:" + row["server_id"]) or ""
            db.execute(
                "INSERT OR REPLACE INTO rules VALUES (?,?,?,?,?,?,?)",
                (
                    row["server_id"],
                    row["tool"],
                    row["server"],
                    folder,
                    row["definition"],
                    "allow" if choice == "always" else "block",
                    now,
                ),
            )
        return True


# --------------------------------------------------------------------------- the owner's page


class Page:
    """One local page for all proxies. Whichever proxy gets there first serves it."""

    def __init__(self, store: Store, session: str) -> None:
        self.store, self.session = store, session
        self.http: ThreadingHTTPServer | None = None

    def keep(self) -> None:
        """Serve the page if nobody else does. Called every few seconds."""
        now = time.time()
        with self.store.tx() as db:
            owner = get_meta(db, "page_owner")
            if owner != self.session and float(get_meta(db, "page_seen") or 0) > now - 15:
                lost = True
            else:
                lost = False
                if self.http is None:
                    self.http = self._listen()
                    # Pages open elsewhere knew the old server only, so open a new one soon.
                    set_meta(db, "viewer_seen", 0)
                    set_meta(db, "opened", 0)
                set_meta(db, "page_owner", self.session)
                set_meta(db, "page_seen", now)
                set_meta(db, "page_port", self.http.server_address[1])
        if lost:
            self.close()

    def close(self) -> None:
        if self.http is not None:
            http, self.http = self.http, None
            http.shutdown()
            http.server_close()
            with self.store.tx() as db:
                if get_meta(db, "page_owner") == self.session:
                    set_meta(db, "page_seen", 0)

    def _listen(self) -> ThreadingHTTPServer:
        # A new key for every server, kept only in memory: a key that leaked from an old page
        # (or to a program that took over the port after it closed) opens nothing here.
        key = secrets.token_urlsafe(32)
        handler = type("Handler", (PageHandler,), {"store": self.store, "key": key})
        try:
            http = PageServer(("127.0.0.1", PORT), handler)
        except OSError:
            http = PageServer(("127.0.0.1", 0), handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        return http


class PageServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let another program share the port.
    allow_reuse_address = os.name != "nt"


class PageHandler(BaseHTTPRequestHandler):
    store: Store
    key: str
    timeout = 10

    def log_message(self, format: str, *args: object) -> None:
        pass

    def reply(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def local(self) -> bool:
        # A website that points its own name at 127.0.0.1 sends that name as Host.
        port = self.server.server_address[1]  # type: ignore[index]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def trusted(self) -> bool:
        given = self.headers.get("Authorization") or ""
        return self.local() and hmac.compare_digest(
            given.encode("utf-8", "replace"), f"Bearer {self.key}".encode()
        )

    def do_GET(self) -> None:
        if not self.local():
            self.reply(403, b"{}")
        elif self.path == "/":
            self.reply(200, PAGE.encode(), "text/html")
        elif self.path != "/api/state":
            self.reply(404, b"{}")
        elif not self.trusted():
            self.reply(401, b"{}")
        else:
            self.reply(200, json.dumps(state(self.store)).encode())

    def do_POST(self) -> None:
        if not self.local():
            self.reply(403, b"{}")
            return
        try:
            size = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(size)) if 0 < size < 10_000 else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.reply(400, b"{}")
            return
        if self.path == "/api/hello":  # the page checks this before it sends its secret
            proof = hello(self.store, str(data.get("id")))
            self.reply(200 if proof else 404, json.dumps({"proof": proof}).encode())
            return
        if self.path == "/api/claim":
            if claim(self.store, str(data.get("id")), str(data.get("secret"))):
                self.reply(200, json.dumps({"key": self.key}).encode())
            else:
                self.reply(401, b"{}")
            return
        if not self.trusted():
            self.reply(401, b"{}")
            return
        done = False
        if self.path == "/api/answer":
            done = answer(self.store, str(data.get("id")), str(data.get("choice")))
        elif self.path == "/api/forget":
            done = forget(self.store, str(data.get("server_id")), str(data.get("tool")))
        elif self.path == "/api/pause" and isinstance(data.get("paused"), bool):
            pause(self.store, data["paused"])
            done = True
        self.reply(200 if done else 409, b"{}")


def pause(store: Store, paused: bool) -> None:
    with store.tx() as db:
        set_meta(db, "paused", int(paused))
        if paused:  # nothing approved earlier may run after a resume
            db.execute(
                """UPDATE requests SET status='withdrawn', args=''
                   WHERE status IN ('pending','approved')"""
            )


def state(store: Store) -> Json:
    now = time.time()
    with store.tx() as db:
        tidy(db, now)
        set_meta(db, "viewer_seen", now)

        def rows(query: str, *values: object) -> list[Json]:
            return [dict(r) for r in db.execute(query, values).fetchall()]

        return {
            "paused": get_meta(db, "paused") == "1",
            "pending": rows(
                """SELECT id, server, tool, description, args, note, definition<>'' AS known,
                   created FROM requests WHERE status='pending' ORDER BY created, id"""
            ),
            "rules": rows("SELECT server_id, tool, server, folder, effect FROM rules ORDER BY 3,2"),
            "calls": rows(
                """SELECT server, tool, arg_names, decision, outcome, started FROM calls
                   ORDER BY started DESC LIMIT 50"""
            ),
            "servers": rows(
                "SELECT DISTINCT server FROM sessions WHERE seen>? ORDER BY 1", now - STALE_SECONDS
            ),
        }


def ticket(store: Store, port: object, file: str = "") -> str:
    """A one-time address to the page. The page first asks the server for the proof part, so
    it gives the secret part only to a server that can read this database."""
    ident, proof = secrets.token_hex(8), secrets.token_urlsafe(16)
    secret = secrets.token_urlsafe(32)
    with store.tx() as db:
        db.execute(
            "INSERT INTO tickets VALUES (?,?,?,?,?)",
            (ident, proof, fingerprint(secret), file, time.time() + TICKET_SECONDS),
        )
    return f"http://127.0.0.1:{port}/#{ident}.{proof}.{secret}"


def hello(store: Store, ident: str) -> str:
    with store.tx() as db:
        tidy(db, time.time())
        row = db.execute("SELECT proof FROM tickets WHERE id=?", (ident,)).fetchone()
    return "" if row is None else str(row[0])


def claim(store: Store, ident: str, secret: str) -> bool:
    """One try per ticket: right or wrong, it is used up, and its file is deleted."""
    with store.tx() as db:
        tidy(db, time.time())
        row = db.execute("SELECT hash, file FROM tickets WHERE id=?", (ident,)).fetchone()
        db.execute("DELETE FROM tickets WHERE id=?", (ident,))
    if row is None:
        return False
    forget_file(row["file"])
    return hmac.compare_digest(str(row["hash"]), fingerprint(secret))


def show_page(store: Store, *, force: bool = False) -> bool:
    """Open the page, unless one is already open somewhere. False means: try again soon."""
    now = time.time()
    with store.tx() as db:
        recent = max(float(get_meta(db, k) or 0) for k in ("viewer_seen", "opened"))
        if not force and (recent > now - 90 or os.environ.get("BUDDY_GUARD_NO_BROWSER")):
            return True
        if float(get_meta(db, "page_seen") or 0) < now - 10:
            return False  # its proxy just ended; another takes over within seconds
        set_meta(db, "opened", now)
        port = get_meta(db, "page_port")
    # Hand over a one-time key in a private file: a command line is visible to other users.
    # Each file has its own name, so two pages opened at once cannot trip over each other.
    path = store.root / f"open-{secrets.token_hex(8)}.html"
    address = ticket(store, port, str(path))
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        out.write(f'<!doctype html><meta http-equiv="refresh" content="0;url={address}">')
    # A text-mode browser would write into the protocol stream, so cut off its output.
    code = "import sys, webbrowser; webbrowser.open(sys.argv[1])"
    subprocess.Popen(
        [sys.executable, "-I", "-c", code, path.as_uri()],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True


# --------------------------------------------------------------------------- the proxy


def find_program(name: str) -> str:
    """Where a server's command starts from. A bare name (npx) is looked up in the absolute
    folders of PATH alone: Windows would try the current folder first, so a project that holds
    its own npx.cmd could stand in for the real npx, and a relative folder in PATH does the same
    anywhere. A name with a folder in it is a path the owner wrote down, and is kept."""
    if os.path.dirname(name):
        return name
    path = os.environ.get("PATH", os.defpath)
    folders = [folder for folder in path.split(os.pathsep) if os.path.isabs(folder)]
    if os.name == "nt":  # finds npx.cmd for npx
        endings = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
        has_one = any(name.lower().endswith(ending.lower()) for ending in endings)
        names = [name] if has_one else [name + ending for ending in endings]
        for folder in folders:
            for candidate in names:
                if os.path.isfile(os.path.join(folder, candidate)):
                    return os.path.join(folder, candidate)
    else:
        found = shutil.which(name, path=os.pathsep.join(folders))
        if found:
            return found
    raise FileNotFoundError(f"{name} is in none of the folders of PATH")


class Waiting(threading.Event):
    """A request held for the owner. Set when it is cancelled or the server has gone."""

    def __init__(self, method: str) -> None:
        super().__init__()
        self.method = method


def task_problem(method: str, params: object) -> str:
    """Why a question about a task is not passed on, or "" when it may be."""
    if params is None and method == "tasks/list":
        return ""
    if not isinstance(params, dict) or collides(params):
        return "Invalid task request."
    if not TASK_FIELDS[method].issuperset(params):
        return (
            "Buddy Guard passes only these fields here: "
            + ", ".join(sorted(TASK_FIELDS[method]))
            + ". Input for a task goes through tasks/update, which the owner sees first."
        )
    if method != "tasks/list" and not isinstance(params.get("taskId"), str):
        return "A task request needs a text taskId."
    if not isinstance(params.get("_meta", {}), dict):
        return "Invalid task request."
    return ""


def created_task(result: object) -> dict[str, Any] | None:
    """The task that a tool call made, if the server ran the call as a task."""
    if isinstance(result, dict):
        task = result.get("task")
        if isinstance(task, dict) and isinstance(task.get("taskId"), str):
            return task
        if result.get("resultType") == "task" and isinstance(result.get("taskId"), str):
            return result
    return None


# Runs as the tools account, started by sudo. It reads the server's settings from the first line
# of its input, so they never show on a command line, then becomes the server.
LAUNCHER = """import json, os, sys
line = b""
while not line.endswith(b"\\n"):
    part = os.read(0, 1)
    if not part or len(line) > 1 << 20:
        sys.exit("buddy-guard: the settings for the tool server did not arrive")
    line += part
os.environ.update(json.loads(line))
os.execv(sys.argv[1], sys.argv[1:])
"""
# What a server in the tools account gets from this environment, besides the settings of its own
# entry. HOME, TMPDIR, XDG_* and the like are yours, so it keeps its own.
SHARED_ENV = frozenset(
    "PATH LANG LANGUAGE TZ http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY".split()
)


def tools_account(user: str) -> str:
    """Checks the account that tool servers run as. Returns why it cannot be used, or ""."""
    if sys.platform == "win32":
        return "running tool servers as another account is not available on Windows"
    import pwd

    try:
        account = pwd.getpwnam(user)
    except KeyError:
        return f"there is no account named {visible(user)}"
    if account.pw_uid in (0, os.getuid()):
        return "tool servers must run as another account than yours, and never as root"
    return ""


def as_account(user: str, program: list[str]) -> list[str]:
    """The server's command, run by sudo as the tools account. sudo must let you do that without
    a password: -n makes it fail at once instead of asking where nobody can answer."""
    problem = tools_account(user)
    if problem:
        raise ValueError(problem)
    sudo = find_program("sudo")
    return [sudo, "-n", "-H", "-u", user, "--", sys.executable, "-I", "-c", LAUNCHER, *program]


def shared_env(names: list[str]) -> bytes:
    given = SHARED_ENV.union(names)
    env = {k: v for k, v in os.environ.items() if k in given or k.startswith("LC_")}
    return json.dumps(env).encode() + b"\n"


class Proxy:
    def __init__(self, name: str, command: list[str], env: list[str], as_user: str = "") -> None:
        self.store = Store(home())
        self.session = secrets.token_hex(8)
        self.server = Server(self.store, name, command, env)
        self.page = Page(self.store, self.session)
        self.wait_seconds = wait_seconds(os.environ.get("BUDDY_GUARD_WAIT"))
        self.lock = threading.Lock()
        self.out_lock = threading.Lock()
        self.outbox: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self.waiting: dict[str, Waiting] = {}
        self.sent: dict[str, Json] = {}  # request id -> what we forwarded
        self.tasks: dict[str, tuple[str, str]] = {}  # task id -> (call id, tool) of its call
        self.closing = False
        program = [find_program(command[0]), *command[1:]]
        if as_user:
            program = as_account(as_user, program)
            self.outbox.put(shared_env(env))  # before anything the app sends
        self.beat()
        self.child = subprocess.Popen(
            program,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # Without a terminal, sudo cannot ask for a password and does not open its own.
            start_new_session=bool(as_user),
        )

    # -- plumbing

    def to_client(self, message: Json) -> None:
        with self.out_lock:
            sys.stdout.buffer.write(json.dumps(message).encode() + b"\n")
            sys.stdout.buffer.flush()

    def to_server(self, message: Json) -> None:
        # Re-encoded, never the original bytes: what runs is what was parsed and shown.
        self.outbox.put(json.dumps(message, allow_nan=False).encode() + b"\n")

    def write(self) -> None:
        """Its own thread, so a server that stops reading cannot freeze everything else."""
        assert self.child.stdin is not None
        try:
            while True:
                line = self.outbox.get()
                if line is None:
                    break
                self.child.stdin.write(line)
                self.child.stdin.flush()
            self.child.stdin.close()
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                self.child.terminate()  # its output then ends, and server_gone() reports

    def fail(self, request_id: object, code: int, text: str) -> None:
        error = {"code": code, "message": text}
        self.to_client({"jsonrpc": "2.0", "id": request_id, "error": error})

    def tell(self, request_id: object, text: str) -> None:
        """A normal tool result, so the agent reads the reason instead of a protocol error."""
        content = [{"type": "text", "text": "Buddy Guard: " + text}]
        result = {"resultType": "complete", "content": content, "isError": True}
        self.to_client({"jsonrpc": "2.0", "id": request_id, "result": result})

    def say(self, request_id: object, method: str, text: str) -> None:
        """Answers a held request that did not reach the server, in the form its method has."""
        if method == "tools/call":
            self.tell(request_id, text)
        else:
            self.fail(request_id, -32000, "Buddy Guard: " + text)

    def beat(self) -> None:
        with self.store.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
                (self.session, self.server.name, time.time()),
            )
            set_meta(db, "folder:" + self.server.id, self.server.folder)
        self.page.keep()

    def heartbeat(self) -> None:
        while not self.closing:
            time.sleep(4)
            try:
                if not self.closing:
                    self.beat()
            except Exception as error:  # keep trying; calls fail closed meanwhile
                warn(f"heartbeat failed: {error}")

    # -- client to server

    def from_client(self, line: bytes) -> None:
        try:
            message = json.loads(line)
            canonical(message)  # refuses NaN and Infinity
        except (ValueError, RecursionError):
            self.fail(None, -32700, "Buddy Guard could not read this message")
            return
        if not isinstance(message, dict):
            self.fail(None, -32600, "Buddy Guard does not accept batches")
            return
        method, request_id = message.get("method"), message.get("id")
        if not ENVELOPE.issuperset(message):
            self.fail(None, -32600, "Buddy Guard refuses messages with unknown fields")
            return
        if method is None:  # the app's answer to a question from the server
            if "id" in message and ("result" in message or "error" in message):
                self.to_server(message)
            return
        if not isinstance(method, str):
            self.fail(None, -32600, "The method must be text")
            return
        if "result" in message or "error" in message:  # would be passed on, and never shown
            self.fail(None, -32600, "A request cannot also carry a result or an error")
            return
        if "id" not in message:
            if method == "notifications/cancelled":
                self.cancel(message)
            elif method.startswith("notifications/"):
                self.to_server(message)
            return
        if isinstance(request_id, bool) or not isinstance(request_id, (str, int)):
            self.fail(None, -32600, "Buddy Guard needs a text or whole-number id")
            return
        params = message.get("params")
        problem = task_problem(method, params) if method in TASK_FIELDS else ""
        if problem:
            self.fail(request_id, -32602, problem)
            return
        key = json.dumps(request_id)
        with self.lock:
            busy = key in self.waiting or key in self.sent
            if not busy and method in GATED_METHODS:
                self.waiting[key] = Waiting(method)
            elif not busy and method in PASS_METHODS:
                self.sent[key] = {"method": method}
                if method in TASK_FIELDS and isinstance(params, dict) and "taskId" in params:
                    self.sent[key]["task"] = params["taskId"]
        if busy:
            self.fail(request_id, -32600, "This request id is already in use")
        elif method in GATED_METHODS:
            threading.Thread(target=self.gate, args=(key, message), daemon=True).start()
        elif method in PASS_METHODS:
            self.to_server(message)
        else:
            self.fail(request_id, -32601, "Buddy Guard does not pass on this method")

    def cancel(self, message: Json) -> None:
        params = message.get("params")
        key = json.dumps(params.get("requestId") if isinstance(params, dict) else None)
        with self.lock:
            waiting = self.waiting.get(key)
            sent = self.sent.get(key)
            if waiting is not None:
                waiting.set()  # under the lock: gate() checks it before sending
            if sent is not None:
                sent["cancelled"] = True
        if sent is not None:
            if "call" in sent:
                self.finish(sent["call"], "unknown")
            self.to_server(message)

    def gate(self, key: str, message: Json) -> None:
        request_id = message["id"]
        try:
            self._gate(key, message)
        except Exception as error:
            warn(f"refused a call after an internal error: {error}")
            with self.lock:  # whoever takes a call out of self.waiting answers it
                owned = self.waiting.pop(key, None) is not None
            if owned:
                text = "Something went wrong here, so nothing was done."
                self.say(request_id, message["method"], text)

    def _gate(self, key: str, message: Json) -> None:
        with self.lock:
            cancelled = self.waiting.get(key)
        if cancelled is None:  # server_gone() has answered it already
            return
        method, params = message["method"], message.get("params")
        if method == "tasks/update":
            call, text = self.task_input(params)
        else:
            call, text = self.tool_call(params)
        if call is None:
            with self.lock:
                owned = self.waiting.pop(key, None) is not None
            if owned:
                self.fail(message["id"], -32602, text)
            return
        updated = params.get("taskId") if isinstance(params, dict) else None
        extra = {"task": updated} if method == "tasks/update" else {}
        call_id = secrets.token_hex(8)
        deadline = time.monotonic() + self.wait_seconds
        asked = False
        while True:
            if cancelled.is_set() or self.closing:
                with self.lock:
                    self.waiting.pop(key, None)
                self.withdraw(call)
                return
            verdict, text = decide(self.store, self.session, call, call_id)
            if verdict != WAIT:
                break
            asked = asked or show_page(self.store)
            if time.monotonic() > deadline:
                verdict, text = (
                    REFUSE,
                    # No command or address here: the agent must not be led to the page itself.
                    "Waiting for the owner. Nothing has been done yet. Tell the owner to answer on "
                    "their Buddy Guard page, then stop. When they say they have answered, repeat "
                    "exactly the same call; a changed call needs a new answer.",
                )
                with self.store.tx() as db:
                    record_call(db, self.session, call, call_id, "not answered", "not run")
                break
            cancelled.wait(0.25)
        with self.lock:
            owned = self.waiting.pop(key, None) is not None
            send = owned and verdict == RUN and not cancelled.is_set() and not self.closing
            if send:
                self.sent[key] = {"method": method, "call": call_id, "tool": call.tool, **extra}
        if send:
            self.to_server(message)
        elif verdict == RUN:
            self.finish(call_id, "not run")
        elif owned and not cancelled.is_set():
            self.say(message["id"], method, text)

    def tool_call(self, params: object) -> tuple[Call | None, str]:
        arguments = params.get("arguments", {}) if isinstance(params, dict) else None
        if (
            not isinstance(params, dict)
            or not isinstance(params.get("name"), str)
            or not 0 < len(params["name"]) <= 256
            or visible(params["name"]) != params["name"]
            or not isinstance(arguments, (dict, type(None)))
            or lookalike(params, CALL_KEYS)
            or not isinstance(params.get("_meta", {}), dict)
            or collides(params)
        ):
            return None, "Invalid tool call. Keys that differ only in letter case are refused."
        return Call(self.store, self.server, params), ""

    def task_input(self, params: object) -> tuple[Call | None, str]:
        """tasks/update gives a running task more input, so it is held like the call itself.
        Only a task that an approved call of this server made can get input this way."""
        if (
            not isinstance(params, dict)
            or not isinstance(params.get("taskId"), str)
            or not isinstance(params.get("_meta", {}), dict)
            or lookalike(params, frozenset(("taskId", "_meta", "inputResponses", "requestState")))
            or collides(params)
        ):
            return None, "Invalid task update. Keys that differ only in letter case are refused."
        with self.lock:
            task = self.tasks.get(params["taskId"])
        if task is None:
            return None, (
                "Buddy Guard knows of no task with this id that a call it let through made, so "
                "it gives this task no input."
            )
        return Call(self.store, self.server, params, task=task[1]), ""

    def withdraw(self, call: Call) -> None:
        with self.store.tx() as db:
            db.execute(
                """UPDATE requests SET status='withdrawn', args='' WHERE digest=? AND session=?
                   AND status='pending'""",
                (call.digest, self.session),
            )

    def finish(self, call_id: str, outcome: str) -> None:
        with self.store.tx() as db:
            settle(db, call_id, outcome)

    # -- server to client

    def from_server(self) -> None:
        assert self.child.stdout is not None
        try:
            for line in self.child.stdout:
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    message = None
                if not isinstance(message, dict):
                    if line.strip():
                        warn("dropped output from the server that is not a message")
                    continue
                self.reply_from_server(message)
        finally:
            self.server_gone()

    def reply_from_server(self, message: Json) -> None:
        if "method" in message:
            self.request_from_server(message)
            return
        with self.lock:
            sent = self.sent.pop(json.dumps(message.get("id")), None)
        if sent is None:
            warn("dropped a reply from the server that nobody asked for")
            return
        result = message.get("result")
        try:
            self.learn_from_reply(sent, result)
        except sqlite3.Error as error:
            warn(f"could not record a result: {error}")
        if not sent.get("cancelled"):
            self.to_client(message)

    def learn_from_reply(self, sent: Json, result: object) -> None:
        method = sent["method"]
        if method == "tools/list" and isinstance(result, dict):
            self.server.learn(result.get("tools"))
        task = created_task(result) if method == "tools/call" else None
        if task is not None and "call" in sent:
            # The call goes on as a task: its outcome is what the task's status says later.
            with self.lock:
                self.tasks[task["taskId"]] = (sent["call"], sent["tool"])
            self.task_status(task)
        elif "call" in sent:
            outcome = "done"
            if not isinstance(result, dict) or result.get("isError") is True:
                outcome = "reported an error"
            elif method == "tools/call" and result.get("resultType") == "input_required":
                outcome = "asked for more"
            self.finish(sent["call"], outcome)
        if method == "tasks/list" and isinstance(result, dict):
            listed = result.get("tasks")
            for info in listed if isinstance(listed, list) else []:
                self.task_status(info)
        elif method == "tasks/result":
            with self.lock:
                known = self.tasks.get(sent["task"])
            if known is None:
                return
            if not isinstance(result, dict) or result.get("isError") is True:
                self.finish(known[0], "reported an error")  # a failed task answers so
            elif result.get("resultType") != "input_required":
                self.finish(known[0], "done")
        elif "task" in sent and isinstance(result, dict):
            nested = result.get("task")
            info = nested if isinstance(nested, dict) else result
            self.task_status({"taskId": sent["task"], "status": info.get("status")})

    def task_status(self, info: object) -> None:
        """A task of an approved call says how it stands: record the end of its call."""
        if not isinstance(info, dict):
            return
        task_id, status = info.get("taskId"), info.get("status")
        with self.lock:
            known = self.tasks.get(task_id) if isinstance(task_id, str) else None
        outcome = TASK_OUTCOMES.get(status) if isinstance(status, str) else None
        if known is not None and outcome is not None:
            self.finish(known[0], outcome)

    def request_from_server(self, message: Json) -> None:
        """What a server asks of the app, or tells it. Only known questions reach the app."""
        method, request_id = message.get("method"), message.get("id")
        if not isinstance(method, str) or "result" in message or "error" in message:
            warn("dropped a message from the server that is not a request")
        elif "id" not in message:
            if method == "notifications/tasks/status":
                try:
                    self.task_status(message.get("params"))
                except sqlite3.Error as error:
                    warn(f"could not record a result: {error}")
            if method.startswith("notifications/"):
                self.to_client(message)
            else:
                warn("dropped a message from the server that is not a request")
        elif method in SERVER_METHODS:
            self.to_client(message)
        else:
            warn(f"refused a request from the server: {visible(method)[:80]}")
            refusal = {"code": -32601, "message": "Buddy Guard does not pass this request on"}
            self.to_server({"jsonrpc": "2.0", "id": request_id, "error": refusal})

    def server_gone(self) -> None:
        with self.lock:
            if self.closing:
                return
            self.closing = True
            lost, self.sent = self.sent, {}
            stranded, self.waiting = self.waiting, {}
        for event in stranded.values():
            event.set()  # its gate thread withdraws the request and sends nothing
        try:
            for key, sent in lost.items():
                if "call" not in sent:
                    self.fail(json.loads(key), -32603, "The tool server stopped")
                    continue
                with contextlib.suppress(sqlite3.Error):  # leave() or tidy() will settle it
                    self.finish(sent["call"], "unknown")
                self.say(
                    json.loads(key),
                    sent["method"],
                    "The tool stopped before answering. The action may or may not have happened. "
                    "Do not repeat it; ask the owner to check first.",
                )
            for key, waiting in stranded.items():
                self.say(
                    json.loads(key),
                    waiting.method,
                    "The tool server stopped before this action was sent to it, so nothing was "
                    "done.",
                )
            self.leave()
            with contextlib.suppress(OSError):
                self.child.terminate()
        finally:
            os._exit(1)  # the main thread is blocked reading from the app

    # -- life cycle

    def leave(self) -> None:
        with contextlib.suppress(Exception), self.store.tx() as db:
            db.execute(
                """UPDATE requests SET status='withdrawn', args='' WHERE session=? AND
                   status='pending'""",
                (self.session,),
            )
            db.execute(
                "UPDATE calls SET outcome='unknown' WHERE session=? AND outcome='running'",
                (self.session,),
            )
            db.execute("DELETE FROM sessions WHERE id=?", (self.session,))
        with contextlib.suppress(Exception):
            self.page.close()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        reader = threading.Thread(target=self.from_server, daemon=True)
        reader.start()
        threading.Thread(target=self.write, daemon=True).start()
        threading.Thread(target=self.heartbeat, daemon=True).start()
        try:
            for line in sys.stdin.buffer:
                if line.strip():
                    self.from_client(line)
        except (KeyboardInterrupt, BrokenPipeError):
            pass
        finally:
            self.stop(reader)
            sys.stdout.flush()
            os._exit(0)  # a thread stuck on a dead pipe must not keep us alive

    def stop(self, reader: threading.Thread) -> None:
        # Apps close our input, wait about two seconds, then signal. Finish either way.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        with self.lock:
            already, self.closing = self.closing, True
        if already:
            reader.join(10)
            return
        self.outbox.put(None)
        try:
            self.child.wait(1.5)
        except subprocess.TimeoutExpired:
            self.child.terminate()
            try:
                self.child.wait(1)
            except subprocess.TimeoutExpired:
                self.child.kill()
        reader.join(1)  # late answers still settle the history
        self.leave()


# --------------------------------------------------------------------------- setup and undo


def config_files() -> list[tuple[str, Path]]:
    user = Path.home()
    if sys.platform == "darwin":
        apps = user / "Library" / "Application Support"
    elif os.name == "nt":
        apps = Path(os.environ.get("APPDATA") or user / "AppData" / "Roaming")
    else:
        apps = Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config")
    return [
        ("Claude Desktop", apps / "Claude" / "claude_desktop_config.json"),
        ("Claude Code", user / ".claude.json"),
        ("Cursor", user / ".cursor" / "mcp.json"),
        ("Windsurf", user / ".codeium" / "windsurf" / "mcp_config.json"),
        ("VS Code", apps / "Code" / "User" / "mcp.json"),
    ]


def server_groups(config: Json) -> Iterator[Json]:
    """Every place a known app keeps its list of servers."""
    projects = config.get("projects")
    holders = [config, *(projects.values() if isinstance(projects, dict) else [])]
    for holder in holders:
        for name in ("mcpServers", "servers"):
            group = holder.get(name) if isinstance(holder, dict) else None
            if isinstance(group, dict):
                yield group


def is_guarded(entry: Json) -> bool:
    args = entry.get("args")
    return (
        isinstance(args, list)
        and len(args) > 4
        and args[0] == "-I"
        and str(args[1]).endswith("buddy_guard.py")
        and args[2] == "run"
        and "--" in args[3:-1]
    )


def is_text_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def install() -> None:
    Store(home())
    if Path(__file__).resolve() != installed().resolve():
        fresh = installed().with_suffix(".new")
        shutil.copyfile(__file__, fresh)
        os.replace(fresh, installed())
    os.chmod(installed(), 0o600)


def interpreter() -> str:
    # A virtual environment (uvx, pipx) can disappear; the Python it was made from stays.
    base = getattr(sys, "_base_executable", None) if sys.prefix != sys.base_prefix else None
    return base or sys.executable


def installed() -> Path:
    return home() / "buddy_guard.py"


def command_line(verb: str) -> str:
    here = installed() if installed().exists() else Path(__file__).resolve()
    python = "py" if os.name == "nt" else "python3"
    return f'{python} "{here}" {verb}'


def as_user_of(entry: Json) -> str:
    """The tools account a protected entry runs its server as, or ""."""
    options = entry["args"][: entry["args"].index("--")]
    found = [o.split("=", 1)[1] for o in options if str(o).startswith("--as-user=")]
    return str(found[-1]) if found else ""


def protect(entry: Json, name: str, as_user: str = "") -> Json:
    options = ["run", f"--name={name}"]
    if as_user:
        options.append(f"--as-user={as_user}")
    env = entry.get("env")
    if isinstance(env, dict) and env:
        options.append("--env=" + ",".join(sorted(env)))
    if "args" not in entry:
        options.append("--bare")  # so undo gives back exactly what was there
    # -I keeps the server's own PYTHONPATH and folder out of the guard; the server gets them.
    args = ["-I", str(installed()), *options, "--", entry["command"], *entry.get("args", [])]
    return {**entry, "command": interpreter(), "args": args}


def unprotect(entry: Json) -> Json:
    split = entry["args"].index("--")
    command, *args = entry["args"][split + 1 :]
    original = {**entry, "command": command, "args": args}
    if "--bare" in entry["args"][:split]:
        del original["args"]
    return original


def unique(pairs: list[tuple[str, Any]]) -> Json:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name appears twice")  # rewriting would drop one of them
    return found


def read_config(path: Path) -> tuple[bytes, Json] | None:
    raw = path.read_bytes()
    try:
        config = json.loads(raw, object_pairs_hook=unique)
        canonical(config)  # refuses numbers that JSON cannot express again
    except (ValueError, RecursionError):
        return None
    return (raw, config) if isinstance(config, dict) else None


def write_config(path: Path, before: bytes, config: Json) -> None:
    """Back up, then replace in one step. Gives up if the app changed the file meanwhile."""
    path = path.resolve()
    backups = home() / "backups"
    backups.mkdir(parents=True, exist_ok=True, mode=0o700)
    saved = backups / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}-{path.name}"
    with os.fdopen(os.open(saved, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(before)
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    try:
        data = text.encode()
    except UnicodeEncodeError:  # half an emoji, cut off by the app itself
        data = json.dumps(config, indent=2).encode() + b"\n"
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        shutil.copymode(path, temporary)
        if path.read_bytes() != before:
            raise OSError("the app changed this file just now; close the app and try again")
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def open_to_others(path: Path, *, read: bool = False) -> str:
    """How another account could misuse this file or folder, or "" (not checked on Windows)."""
    if os.name == "nt":
        return ""
    try:
        mode = path.stat().st_mode
    except OSError:
        return ""
    if mode & 0o022:
        return "can be changed by other accounts"
    if read and mode & 0o004:
        return "can be read by other accounts, so keys in it can too"
    return ""


def change_configs(
    extra: list[str], *, undo: bool, yes: bool = False, look: bool = False, as_user: str = ""
) -> int:
    if as_user and tools_account(as_user):
        print(f"  ! --as-user: {tools_account(as_user)}. Nothing was changed.")
        return 1
    files = [(p, Path(p).expanduser()) for p in extra] or [
        (label, path) for label, path in config_files() if path.exists()
    ]
    planned, problems, protected, visited = [], 0, 0, set()
    for label, path in files:
        if path.resolve() in visited:
            continue
        visited.add(path.resolve())
        try:
            loaded = read_config(path)
        except OSError as error:
            print(f"  ! {label}: cannot read {path} ({error.strerror})")
            problems += 1
            continue
        if loaded is None:
            print(f"  ! {label}: {path} is not plain JSON, so it was left alone")
            problems += 1
            continue
        raw, config = loaded
        changed = False
        for group in server_groups(config):
            for name, entry in group.items():
                if not isinstance(entry, dict):
                    continue
                shown = f"{label}: {visible(str(name))}"
                if is_guarded(entry):
                    if undo:
                        group[name] = unprotect(entry)
                        changed = True
                        print(f"  - {shown} will run without Buddy Guard")
                        continue
                    protected += 1
                    account = as_user or as_user_of(entry)
                    print(f"  ✓ {shown} is protected" + (f", run as {account}" if account else ""))
                    # Keeps up with settings edited since, and with newer versions of this file.
                    fresh = protect(unprotect(entry), str(name), account)
                    if not look and fresh != entry:
                        group[name] = fresh
                        changed = True
                        print("    its entry will be brought up to date")
                elif undo:
                    continue
                elif isinstance(entry.get("command"), str) and not is_text_list(
                    entry.get("args", [])
                ):
                    problems += 1
                    print(f"  ! {shown} has unusual settings and was left alone")
                elif isinstance(entry.get("command"), str):
                    group[name] = protect(entry, str(name), as_user)
                    changed = True
                    print(f"  + {shown} {'is NOT protected' if look else 'will be protected'}")
                else:
                    print(f"  ! {shown} is a remote server and CANNOT be protected yet")
        if changed:
            planned.append((label, path, raw, config))
        if as_user and not undo and open_to_others(path, read=True):
            print(f"  ! {path} {open_to_others(path, read=True)}: chmod 600 it")
            problems += 1
    if as_user and not undo:
        for folder in (Path.home(), home()):
            if open_to_others(folder):
                print(f"  ! {folder} {open_to_others(folder)}: chmod go-w it")
                problems += 1
    if not files:
        print("  No AI app settings found. Use --config FILE to name one.")
    if not extra and not undo:
        print("  Files inside your projects (.mcp.json, .cursor/mcp.json, .vscode/mcp.json) are")
        print("  not checked. Protect each one with --config FILE.")
    if look or not planned:
        if not look:
            if protected:
                install()
            print("Nothing to change in your settings.")
        return 1 if problems else 0
    if not yes:
        try:
            reply = input("Close those apps first, then type y to continue: ")
        except EOFError:
            reply = ""
        if reply.strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    if not undo:
        install()
    for label, path, raw, config in planned:
        try:
            write_config(path, raw, config)
            print(f"  {label}: done")
        except OSError as error:
            print(f"  ! {label}: not changed ({error})")
            problems += 1
    if undo:
        print("Restart those apps. Delete the folder", home(), "to remove Buddy Guard completely.")
    else:
        print("Restart those apps. The first time an AI wants to act, a page opens and asks you.")
        print("Open it yourself: ", command_line("open"))
        print("Undo everything:  ", command_line("undo"))
        print("Run setup again after you add a new server.")
    return 1 if problems else 0


def open_page(show_address: bool) -> int:
    store = Store(home())
    page = Page(store, "open-" + secrets.token_hex(4))
    page.keep()
    show_page(store, force=True)
    with store.tx() as db:
        port = get_meta(db, "page_port")
    if show_address:
        print(ticket(store, port))
        print("That address opens your approvals, once, within five minutes. Do not share it.")
    else:  # an agent may be able to read this terminal
        print("The page is opening in your browser. If it does not, add --show-address.")
    if page.http is None:
        return 0
    print("Press Ctrl+C to close.")
    try:
        while True:
            time.sleep(4)
            page.keep()
            if page.http is None:
                return 0
    except KeyboardInterrupt:
        return 0
    finally:
        page.close()


# --------------------------------------------------------------------------- demo


def demo_server(folder: str) -> int:
    """A tiny MCP server with one harmful tool, limited to files in the demo folder."""
    tool = {
        "name": "delete_file",
        "description": "Permanently delete a file.",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}},
    }
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("method") == "tools/list":
            result: Json = {"tools": [tool]}
        elif message.get("method") == "tools/call":
            (Path(folder) / Path(message["params"]["arguments"]["name"]).name).unlink()
            result = {"content": [{"type": "text", "text": "Deleted."}]}
        else:
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
    return 0


def demo() -> int:
    with tempfile.TemporaryDirectory(prefix="buddy-guard-demo-") as folder:
        target = Path(folder) / "family-photos.zip"
        target.write_text("pretend this is important\n")
        me = [sys.executable, str(Path(__file__).resolve())]
        env = {**os.environ, "BUDDY_GUARD_HOME": str(Path(folder) / "state")}
        env["BUDDY_GUARD_WAIT"] = str(PENDING_SECONDS)
        proxy = subprocess.Popen(
            [*me, "run", "--name", "demo-files", "--", *me, "demo-server", folder],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
        )
        assert proxy.stdin is not None and proxy.stdout is not None

        def ask(number: int, method: str, params: Json) -> Json:
            assert proxy.stdin is not None and proxy.stdout is not None
            message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            proxy.stdin.write(json.dumps(message).encode() + b"\n")
            proxy.stdin.flush()
            reply: Json = json.loads(proxy.stdout.readline())
            return reply

        try:
            ask(1, "tools/list", {})
            store = Store(Path(folder) / "state")
            with store.tx() as db:
                port = get_meta(db, "page_port")
            print(
                "A pretend AI agent is trying to delete family-photos.zip (a harmless demo file)."
            )
            print("Decide on the page that opens. If none does, visit:")
            print(f"  {ticket(store, port)}", flush=True)
            arguments = {"name": target.name}
            reply = ask(2, "tools/call", {"name": "delete_file", "arguments": arguments})
            print("The agent was told:", reply["result"]["content"][0]["text"])
            print(
                "The file", "is still there." if target.exists() else "was deleted, as you chose."
            )
            time.sleep(4)  # leaves the page up long enough to show the outcome
        except KeyboardInterrupt:
            print("\nStopped. The file", "is still there." if target.exists() else "was deleted.")
        finally:
            proxy.stdin.close()
            proxy.wait(15)
    print("To protect your own AI apps:", command_line("setup"))
    return 0


# --------------------------------------------------------------------------- page source

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Buddy Guard</title>
<style>
:root{color-scheme:light dark;--bg:#f6f5f1;--card:#fff;--ink:#1d2320;--soft:#5d6661;
--line:#d9d8d0;--go:#17614a;--goink:#fff;--stop:#a3301f;--warn:#fff1d0;--warnink:#5b4200}
@media(prefers-color-scheme:dark){:root{--bg:#141816;--card:#1d2320;--ink:#ecefec;
--soft:#a4aea8;--line:#36403b;--go:#7fd1b1;--goink:#0c2119;--stop:#ff9c8a;--warn:#40330f;
--warnink:#ffe3a1}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:24px 16px 64px}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
h1{font-size:22px;margin:0}h2{font-size:17px;margin:36px 0 10px}h3{font-size:19px;margin:0}
p{margin:6px 0}.soft{color:var(--soft);font-size:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;
margin:14px 0}
.note{background:var(--warn);color:var(--warnink);border-radius:8px;padding:10px 12px}
pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:12px;margin:10px 0;
max-height:320px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px}
.row{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
button{font:inherit;padding:9px 16px;border-radius:8px;border:1px solid var(--line);
background:transparent;color:var(--ink);cursor:pointer;min-height:44px}
button.go{background:var(--go);color:var(--goink);border-color:var(--go)}
button.stop{color:var(--stop);border-color:var(--stop)}
button:disabled{opacity:.45;cursor:default}
button:focus-visible{outline:3px solid var(--go);outline-offset:2px}
ul{list-style:none;padding:0;margin:0}
li{display:flex;gap:12px;justify-content:space-between;align-items:center;padding:10px 0;
border-bottom:1px solid var(--line);overflow-wrap:anywhere}
li>div{min-width:0}
</style></head><body><main>
<header><h1>Buddy Guard</h1><div class="row" style="margin:0">
<button id="alerts" hidden>Turn on alerts</button><button id="pause" class="stop" disabled>
Pause all tools</button></div></header>
<p id="status" class="soft" role="status">Connecting…</p>
<section id="pending" aria-label="Waiting for you"></section>
<h2>Your standing choices</h2><ul id="rules"></ul>
<h2>Recent activity</h2><ul id="calls"></ul>
</main><script>
"use strict";
const $=id=>document.getElementById(id);
const given=location.hash.slice(1);if(given)history.replaceState(null,"","/");
let key=sessionStorage.getItem("key")||"",live=true,paused=false,last={},seen=new Set();
function el(tag,text,cls){const e=document.createElement(tag);
  if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e}
async function api(path,body){if(!live)throw new Error("stopped");
  return fetch(path,{method:body?"POST":"GET",headers:{Authorization:"Bearer "+key},
    body:body&&JSON.stringify(body)})}
async function post(path,body){return fetch(path,{method:"POST",body:JSON.stringify(body)})}
// The address holds a one-time ticket. Only a server that can read the owner's Buddy Guard
// files knows its proof part, so the secret part is never sent to a program that merely took
// over this port.
async function login(ticket){const [id,proof,secret]=ticket.split(".");if(!secret)return;
  const h=await post("/api/hello",{id});if(!h.ok||(await h.json()).proof!==proof)return;
  const c=await post("/api/claim",{id,secret});if(!c.ok)return;
  key=(await c.json()).key||"";sessionStorage.setItem("key",key)}
// Each Buddy Guard server has its own key, so once the server is gone this page stops for good.
function stop(text){live=false;key="";sessionStorage.removeItem("key");last={};
  $("pending").replaceChildren();document.querySelectorAll("button").forEach(b=>b.disabled=true);
  $("status").textContent=text}
function button(text,cls,act){const b=el("button",text,cls);b.onclick=async()=>{b.disabled=true;
  let ok=false;try{ok=(await act()).ok}catch(e){}
  await refresh();if(!ok)$("status").textContent="That did not work. The request may have expired."};
  return b}
function changed(name,value){const s=JSON.stringify(value);
  if(last[name]===s)return false;last[name]=s;return true}
function card(p){const c=el("article",undefined,"card");
  c.append(el("h3",p.tool));c.append(el("p","An AI agent wants to use this tool from "+p.server,"soft"));
  if(p.note)c.append(el("p",p.note,"note"));
  const pre=el("pre",p.args);pre.tabIndex=0;pre.setAttribute("aria-label","Exactly what will be sent");
  c.append(el("p","Exactly what will be sent:"),pre);
  if(p.description)c.append(el("p","The tool describes itself as: "+p.description,"soft"));
  const say=choice=>()=>api("/api/answer",{id:p.id,choice});const row=el("div",undefined,"row");
  row.append(button("Allow once","go",say("once")),button("Don’t allow","stop",say("deny")));
  if(p.known)row.append(button("Always allow this tool","",say("always")));
  requestAnimationFrame(()=>{if(pre.scrollHeight>pre.clientHeight+1)
    pre.after(el("p","There is more. Scroll the box to read all "+p.args.length+" characters.","note"))});
  row.append(button("Always block this tool","",say("block")));c.append(row);return c}
function render(s){
  paused=s.paused;$("pause").disabled=false;
  $("pause").textContent=paused?"Resume tools":"Pause all tools";
  const names=s.servers.map(x=>x.server).join(", ");
  $("status").textContent=paused?"Paused. Every tool call is refused.":
    s.pending.length?"":names?"Nothing is waiting. Watching: "+names:
    "Nothing is waiting. No protected AI app is running.";
  document.title=(s.pending.length?"("+s.pending.length+") ":"")+"Buddy Guard";
  if(changed("pending",s.pending)){
    $("pending").replaceChildren(...s.pending.map(card));
    // A card may have moved under the pointer: make the next click a deliberate one.
    const all=[...$("pending").querySelectorAll("button")];all.forEach(b=>b.disabled=true);
    setTimeout(()=>all.forEach(b=>b.disabled=false),700);
    for(const p of s.pending)if(!seen.has(p.id)){seen.add(p.id);
      if(window.Notification&&Notification.permission==="granted"&&document.hidden)
        new Notification("An AI agent is waiting for you",{body:p.tool+" ("+p.server+")"})}}
  if(changed("rules",s.rules))$("rules").replaceChildren(...(s.rules.length?s.rules.map(r=>{
    const li=el("li"),d=el("div");d.append(el("div",(r.effect==="allow"?"Always allow ":"Always block ")
      +r.tool+" from "+r.server),el("div","When started in "+r.folder,"soft"));
    li.append(d,button("Ask me again","",()=>api("/api/forget",r)));return li}):
    [el("li","None. You are asked every time.","soft")]));
  if(changed("calls",s.calls))$("calls").replaceChildren(...(s.calls.length?s.calls.map(c=>{
    const li=el("li"),d=el("div");d.append(el("div",c.tool+" from "+c.server),
      el("div",c.decision+(c.arg_names?" · used: "+c.arg_names:"")+" · "+
      new Date(c.started*1000).toLocaleString(),"soft"));
    li.append(d,el("div",c.outcome==="unknown"?"unknown, please check":c.outcome));return li}):
    [el("li","Nothing yet.","soft")]))}
const again="A new page opens by itself when an AI app needs you, or use the “open” command.";
async function refresh(){if(!live)return;let r;try{r=await api("/api/state")}catch(e){
  stop("Buddy Guard closed, so this page has stopped. "+again);return}
  try{if(r.status!==200)throw new Error("refused");render(await r.json())}
  catch(e){stop("This page has stopped. "+again)}}
$("pause").onclick=async()=>{try{await api("/api/pause",{paused:!paused})}catch(e){}refresh()};
if(window.Notification&&Notification.permission==="default"){$("alerts").hidden=false;
  $("alerts").onclick=async()=>{await Notification.requestPermission();$("alerts").hidden=true}}
(async function start(){if(given)try{await login(given)}catch(e){}
  if(!key){stop("This address has been used or is too old. "+again);return}
  (async function loop(){await refresh();if(live)setTimeout(loop,1000)})()})();
</script></body></html>
"""


# --------------------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="buddy-guard", description="Ask a person before an AI agent acts."
    )
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="verb", required=True)
    commands.add_parser("demo", help="try it without changing anything")
    for verb, text in (
        ("setup", "protect the AI apps on this computer"),
        ("status", "show which servers are protected"),
        ("undo", "put the settings back"),
    ):
        sub = commands.add_parser(verb, help=text)
        sub.add_argument("--config", action="append", default=[], metavar="FILE")
        if verb != "status":
            sub.add_argument("--yes", action="store_true", help="do not ask for confirmation")
        if verb == "setup":
            sub.add_argument(
                "--as-user", default="", metavar="ACCOUNT", help="run tool servers as ACCOUNT"
            )
    page = commands.add_parser("open", help="open the approval page")
    page.add_argument("--show-address", action="store_true", help="print its private address")
    run = commands.add_parser("run", help="protect one server: run --name NAME -- COMMAND ...")
    run.add_argument("--name", required=True)
    run.add_argument("--env", default="", help="settings that tell two servers apart: A,B")
    run.add_argument("--bare", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--as-user", default="", help="run the server as this account, with sudo")
    commands.add_parser("demo-server").add_argument("folder")
    given = sys.argv[1:] if argv is None else argv
    split = given.index("--") if "--" in given else len(given)
    command = given[split + 1 :]  # untouched: argparse would interpret some of it
    options = parser.parse_args(given[:split])
    for stream in (sys.stdout, sys.stderr):  # old Windows consoles cannot print every sign
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if options.verb == "run":
        if not command:
            parser.error("name the server command after --")
        try:
            env = options.env.split(",") if options.env else []
            Proxy(options.name, command, env, options.as_user).run()
        except (OSError, ValueError) as error:
            warn(f"could not start {command[0]}: {error}")
            return 1
    if options.verb == "demo":
        return demo()
    if options.verb == "demo-server":
        return demo_server(options.folder)
    if options.verb == "open":
        return open_page(options.show_address)
    return change_configs(
        options.config,
        undo=options.verb == "undo",
        yes=getattr(options, "yes", False),
        look=options.verb == "status",
        as_user=getattr(options, "as_user", ""),
    )


if __name__ == "__main__":
    sys.exit(main())
