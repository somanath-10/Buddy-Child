# Buddy Guard: what was checked

22 December 2026. **This is not a gate report.** No phase status or owner acceptance changed,
P13 stays BLOCKED, and the scope is ADR proposal A35.

| Check | Result |
|---|---|
| `python3 -m unittest discover -s guard/tests` on macOS, Python 3.9.6 and 3.12 | 28 passed. Real proxy, tool server and page as separate processes |
| Demo in a browser: refuse, then allow | The file stayed, then was deleted |
| The page opens by itself in the default browser (macOS) | Yes |
| `setup`, `status`, `undo` on settings written by the real Claude Code CLI, in a throwaway folder | Protected, then restored |
| `make lint typecheck check-package` | PASS |
| Independent security review | 3 high, 7 medium and 6 low findings, all fixed |
| Real Claude agent (Claude Code 2.1.353, one-off prompts, throwaway settings), 23 December 2026 | Allowed: the file was deleted. Refused, or nobody answered: it stayed |
| Claude Desktop, Cursor, Windsurf, VS Code; an interactive session | **NOT RUN** |
| The same tests on Linux (arm64, Python 3.12.13), in a container with no network | 28 passed |
| [CI on `b54ade6`](https://github.com/somanath-10/Buddy-Child/actions/runs/51128398085): Windows and Linux, Python 3.9 and 3.13 | PASS |
| The same CI run on macOS | **NOT RUN**: GitHub supplied no machine, so the run is marked failed |

The most serious finding was a bypass: a request could carry a second key that differed only in
letter case, which some tool servers accept. Messages with unknown fields, and calls with such
look-alike keys, are now refused. The other two high findings left a tool server running, or the
guard stuck, when the app closed. Regression tests cover all three.

The real session showed one more weakness: the "waiting" message named a command that prints the
page's private address, so an agent with a shell could have been led to approve itself. The
message no longer names a command, and `open` prints the address only with `--show-address`.

To remove it: run `undo`, then revert the commit. Nothing in Buddy or child-ai depends on it.

## 24 December 2026: tasks, server requests and a separate tools account

Not a gate report either. What changed:

- A `tools/call` made as a task is held as before, and its history entry now stays `running`
  until a task status says how it ended (before: `done` as soon as the task was created).
  `tasks/update`, which gives a running task more input, now waits for the owner as the task's
  tool; it is refused for a task that no call let through by this guard made. The other
  `tasks/*` requests may carry only `taskId` (or `cursor`) and `_meta`.
- A tool server may ask the app only `ping`, `roots/list`, sampling, elicitation and `tasks/*`
  questions; anything else gets "method not found" from the guard and never reaches the app.
- `completion/complete` and `logging/setLevel` still pass without a question; the README now
  says so, with the other reads.
- Opt-in, macOS and Linux: `setup --as-user ACCOUNT` runs every tool server as another account
  through `sudo -n`, so a server can no longer change the answers, the guard or the app's
  settings. The README lists what the owner must set up. Not available on Windows.

| Check | Result |
|---|---|
| Guard tests, Linux, Python 3.13 and 3.11 (`unittest`), and pytest | 56 tests, 1 skipped (the real-sudo test, opt-in) |
| The real-sudo test with `BUDDY_GUARD_TEST_AS_USER=nobody`, as root | Passed: the server ran as `nobody` and could not write `guard.db` |
| End to end: `setup --as-user nobody`, the entry started as an app starts it, task call, task input, server request | All 20 checks passed |
| macOS and Windows | **NOT RUN** here. The Windows paths refuse `--as-user`; the macOS steps in the README are untested |
| The 2026-07-28 revision's own text for `tasks/update` | **NOT CHECKED** (no network). The guard holds `tasks/update` whatever it carries |
